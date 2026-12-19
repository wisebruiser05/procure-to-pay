"""invoices.py - supplier invoices: looking them up, and asking to record them or change their status.

  record_invoice         an Analyst (or the agent acting for them) proposes the invoice with a routing
                         status. When the Manager approves the request on the agent page, the invoice is
                         recorded; one proposed as READY FOR APPROVAL is recorded as APPROVED: that approval
                         is the Manager's approval of the invoice (ap-policy.pdf §AP-2.2, §AP-7.5) and is
                         written to the audit log as "invoice_approved".
  update_invoice_status  e.g. ON HOLD -> READY FOR APPROVAL once the goods arrived (§AP-10); approved by
                         the Manager, which again approves the invoice.

Two things are checked again at the moment of approval, whatever was proposed: a duplicate is recorded
as DUPLICATE (§AP-6.3), and an invoice from a blocked supplier as ON HOLD (§AP-7.8), never approved.
"""

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from procure_to_pay.audit import audit_log
from procure_to_pay.database.tables import (
    ROUTING_STATUSES,
    ChangeRequest,
    Invoice,
    InvoiceLine,
    InvoiceStatus,
    PurchaseOrder,
    Supplier,
    SupplierStatus,
)
from procure_to_pay.formatting import format_inr
from procure_to_pay.services.access_control import Actor, Permission, require
from procure_to_pay.services.check_result import AP_POLICY, cite
from procure_to_pay.services.duplicate_checks import check_duplicates, find_possible_duplicates
from procure_to_pay.services.errors import BusinessRuleError, NotFound
from procure_to_pay.services.invoice_facts import InvoiceFacts
from procure_to_pay.services.purchase_orders import close_if_complete
from procure_to_pay.services.request_handling import PreparedRequest, money_text, paged_results, quantity_text
from procure_to_pay.services.suppliers import existing_supplier


def status_label(status: str) -> str:
    return status.replace("_", " ").upper()


def what_blocks_approval(session: Session, facts: InvoiceFacts, supplier: Supplier) -> tuple[str, str, str] | None:
    """(status, rule, why) when the invoice may not be approved whatever was proposed, else None."""
    duplicates = check_duplicates(session, facts)
    if not duplicates.passed:
        return InvoiceStatus.DUPLICATE, cite(AP_POLICY, "AP-6.3"), "; ".join(duplicates.problems)
    if supplier.status == SupplierStatus.BLOCKED:
        return InvoiceStatus.ON_HOLD, cite(AP_POLICY, "AP-7.8"), f"{supplier.name} is blocked: {supplier.status_reason}"
    return None


def approve(session: Session, invoice: Invoice, decider: Actor) -> None:
    """The Manager's approval of the invoice (ap-policy.pdf §AP-2.2), in the audit log with their role."""
    invoice.status = InvoiceStatus.APPROVED
    invoice.policy_citations = list(dict.fromkeys([*invoice.policy_citations, cite(AP_POLICY, "AP-2.2"),
                                                   cite(AP_POLICY, "AP-7.5")]))
    session.flush()
    audit_log.record(session, decider, "invoice_approved", "approve invoice", target_reference=invoice.invoice_number,
                     details={"invoice_id": invoice.id, "total_amount": invoice.total_amount,
                              "run_id": invoice.run_id})


# ------------------------------------------------------------------------------------- look-ups

def invoice_summary(invoice: Invoice) -> dict:
    return {"invoice_id": invoice.id, "invoice_number": invoice.invoice_number, "supplier_id": invoice.supplier_id,
            "supplier_name": invoice.supplier.name, "invoice_date": invoice.invoice_date,
            "po_number": invoice.po_number, "total_amount": money_text(invoice.total_amount),
            "status": invoice.status}


def invoice_details(session: Session, invoice: Invoice) -> dict:
    return {
        **invoice_summary(invoice), "currency": invoice.currency, "supplier_gstin": invoice.supplier_gstin,
        "place_of_supply_state_code": invoice.place_of_supply_state_code,
        "subtotal": money_text(invoice.subtotal), "cgst_amount": money_text(invoice.cgst_amount),
        "sgst_amount": money_text(invoice.sgst_amount), "igst_amount": money_text(invoice.igst_amount),
        "status_reason": invoice.status_reason, "policy_citations": invoice.policy_citations,
        "check_results": invoice.check_results.get("checks", []),
        "lines": [{"line_number": line.line_number, "item_code": line.item_code, "description": line.description,
                   "quantity": quantity_text(line.quantity), "unit_price": money_text(line.unit_price),
                   "line_total": money_text(line.line_total)} for line in invoice.lines],
        "file_name": invoice.file_name, "page_count": invoice.page_count,
        "recorded_via_channel": invoice.recorded_via_channel, "run_id": invoice.run_id,
        "recorded_from_request_id": invoice.recorded_from_request_id, "recorded_at": invoice.created_at,
    }


def search_invoices(session: Session, actor: Actor, text: str | None = None, supplier_id: str | None = None,
                    status: str | None = None, po_number: str | None = None, limit: int | None = None,
                    offset: int | None = None) -> dict:
    require(actor, Permission.VIEW_RECORDS)
    query = select(Invoice).join(Supplier)
    if text and text.strip():
        pattern = f"%{text.strip()}%"
        query = query.where(or_(Invoice.invoice_number.ilike(pattern), Supplier.name.ilike(pattern),
                                Invoice.po_number.ilike(pattern)))
    if supplier_id:
        query = query.where(Invoice.supplier_id == supplier_id.strip().upper())
    if status:
        query = query.where(Invoice.status.in_([part.strip() for part in status.split(",")]))
    if po_number:
        query = query.where(Invoice.po_number == po_number.strip().upper())
    return paged_results(session, query.order_by(Invoice.invoice_date.desc(), Invoice.id.desc()), invoice_summary,
                         limit, offset)


def existing_invoice(session: Session, invoice_id) -> Invoice:
    try:
        invoice = session.get(Invoice, int(invoice_id))
    except (TypeError, ValueError):
        invoice = None
    if invoice is None:
        raise NotFound(f"There is no invoice #{invoice_id}.")
    return invoice


def get_invoice(session: Session, actor: Actor, invoice_id) -> dict:
    require(actor, Permission.VIEW_RECORDS)
    return invoice_details(session, existing_invoice(session, invoice_id))


def find_duplicate_invoices(session: Session, actor: Actor, values: dict) -> list[dict]:
    """Recorded invoices and waiting requests that look like this one (ap-policy.pdf §AP-6)."""
    require(actor, Permission.VIEW_RECORDS)
    return find_possible_duplicates(session, InvoiceFacts.from_values(values))


# ------------------------------------------------------------------------------------- record_invoice

def prepare_record_invoice(session: Session, actor: Actor, values: dict) -> PreparedRequest:
    facts = InvoiceFacts.from_values(values.get("invoice") or values)
    supplier = existing_supplier(session, facts.supplier_id)
    routing_status = str(values.get("routing_status") or "").strip().lower()
    if routing_status not in ROUTING_STATUSES:
        raise BusinessRuleError(f"Propose one routing status: {', '.join(ROUTING_STATUSES)} (ap-policy.pdf §AP-7).")
    if routing_status == InvoiceStatus.READY_FOR_APPROVAL and (blocked := what_blocks_approval(session, facts, supplier)):
        status, rule, why = blocked
        raise BusinessRuleError(f"This invoice cannot be READY FOR APPROVAL: {why}. Propose {status_label(status)} "
                                f"({rule}).")
    proposed = {"invoice": facts.to_values(), "routing_status": routing_status,
                "file_name": values.get("file_name"), "page_count": values.get("page_count"),
                "check_results": values.get("check_results") or []}
    return PreparedRequest(f"Record {facts.invoice_number} ({supplier.name}, {format_inr(facts.total_amount)}) as "
                           f"{status_label(routing_status)}", facts.invoice_number, proposed,
                           policy_citations=[cite(AP_POLICY, "AP-7.1")])


def apply_record_invoice(session: Session, request: ChangeRequest, decider: Actor) -> str:
    """Record the invoice, checking again first. Ready for approval + the Manager's approval = APPROVED."""
    proposed = request.proposed_values
    facts = InvoiceFacts.from_values(proposed["invoice"], change_request_id=request.id)
    supplier = existing_supplier(session, facts.supplier_id)
    status, note = proposed["routing_status"], ""
    citations = list(request.policy_citations or [])
    blocked = what_blocks_approval(session, facts, supplier)
    if blocked and status != blocked[0] and status in (InvoiceStatus.READY_FOR_APPROVAL, InvoiceStatus.ON_HOLD):
        status, rule, why = blocked
        note = f" Re-checked on approval: {why}, so recorded as {status_label(status)}."
        citations.append(rule)
    invoice = Invoice(
        supplier_id=supplier.id, invoice_number=facts.invoice_number, invoice_date=facts.invoice_date,
        po_number=facts.po_number if facts.po_number and session.get(PurchaseOrder, facts.po_number) else None,
        supplier_gstin=facts.supplier_gstin, place_of_supply_state_code=facts.place_of_supply_state_code,
        subtotal=facts.subtotal, cgst_amount=facts.cgst_amount, sgst_amount=facts.sgst_amount,
        igst_amount=facts.igst_amount, total_amount=facts.total_amount, status=status,
        status_reason=(request.reason or "Recorded from an approved request.") + note,
        policy_citations=list(dict.fromkeys(citations)), check_results={"checks": proposed.get("check_results") or []},
        file_sha256=facts.file_sha256, file_name=proposed.get("file_name"), page_count=proposed.get("page_count"),
        recorded_via_channel=request.requested_via_channel, run_id=request.run_id, recorded_from_request_id=request.id)
    invoice.lines = [InvoiceLine(line_number=line.line_number, item_code=line.item_code, description=line.description,
                                 quantity=line.quantity, unit_price=line.unit_price, line_total=line.line_total)
                     for line in facts.lines]
    session.add(invoice)
    session.flush()
    close_if_complete(session, invoice.purchase_order)
    if status == InvoiceStatus.READY_FOR_APPROVAL:
        approve(session, invoice, decider)
        return f"Recorded as invoice #{invoice.id} and APPROVED for payment by {decider.full_name}."
    return f"Recorded as invoice #{invoice.id}, status {status_label(status)}.{note}"


# ------------------------------------------------------------------------------------- update_invoice_status

def check_status_change(session: Session, invoice: Invoice, new_status: str) -> None:
    if invoice.status not in ROUTING_STATUSES:
        raise BusinessRuleError(f"Invoice {invoice.invoice_number} is {status_label(invoice.status)}; its status can "
                                "no longer be changed.")
    if new_status not in ROUTING_STATUSES:
        raise BusinessRuleError(f"The new status must be one of: {', '.join(ROUTING_STATUSES)}. A Manager's approval "
                                "of a change to READY FOR APPROVAL is what approves an invoice (ap-policy.pdf §AP-10).")
    if new_status == invoice.status:
        raise BusinessRuleError(f"Invoice {invoice.invoice_number} is already {status_label(new_status)}.")
    if new_status == InvoiceStatus.READY_FOR_APPROVAL:
        blocked = what_blocks_approval(session, InvoiceFacts.from_stored_invoice(invoice), invoice.supplier)
        if blocked:
            raise BusinessRuleError(f"It cannot be READY FOR APPROVAL: {blocked[2]} ({blocked[1]}).")


def prepare_update_invoice_status(session: Session, actor: Actor, values: dict) -> PreparedRequest:
    invoice = existing_invoice(session, values.get("invoice_id"))
    new_status = str(values.get("new_status") or "").strip().lower()
    check_status_change(session, invoice, new_status)
    return PreparedRequest(f"{invoice.invoice_number} ({invoice.supplier.name}): {status_label(invoice.status)} → "
                           f"{status_label(new_status)}", invoice.invoice_number,
                           {"invoice_id": invoice.id, "new_status": new_status}, {"status": invoice.status},
                           [cite(AP_POLICY, "AP-10")])


def apply_update_invoice_status(session: Session, request: ChangeRequest, decider: Actor) -> str:
    invoice = existing_invoice(session, request.proposed_values["invoice_id"])
    new_status = request.proposed_values["new_status"]
    check_status_change(session, invoice, new_status)
    invoice.status = new_status
    invoice.status_reason = request.reason
    invoice.policy_citations = list(dict.fromkeys([*request.policy_citations, cite(AP_POLICY, "AP-10")]))
    if new_status == InvoiceStatus.READY_FOR_APPROVAL:
        approve(session, invoice, decider)
        return f"Invoice {invoice.invoice_number} is now APPROVED for payment by {decider.full_name}."
    return f"Invoice {invoice.invoice_number} is now {status_label(new_status)}."
