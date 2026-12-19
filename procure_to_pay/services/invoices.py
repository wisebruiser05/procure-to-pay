"""invoices.py - supplier invoices: looking them up, checking them, and asking to record them or
change their routing status.

  record_invoice         an Analyst (or their agent) proposes the invoice with a routing status;
                         the system runs its own checks and never accepts READY FOR APPROVAL for a
                         duplicate, a GST failure or a blocked supplier (ap-policy.pdf §AP-6.3, §AP-7.7, §AP-7.8)
  update_invoice_status  e.g. ON HOLD -> READY FOR APPROVAL once the goods arrived (§AP-10)

Approving an invoice for PAYMENT is not a change request: a Manager does it directly on the screen
(invoice_approvals.py).
"""

from datetime import timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import (
    ROUTING_STATUSES,
    ChangeRequest,
    Invoice,
    InvoiceLine,
    InvoiceStatus,
    PurchaseOrder,
    UNPAID_STATUSES,
    Supplier,
)
from procure_to_pay.formatting import format_inr
from procure_to_pay.services.access_control import Actor, Permission, require
from procure_to_pay.services.check_result import AP_POLICY, cite
from procure_to_pay.services.duplicate_checks import find_possible_duplicates
from procure_to_pay.services.errors import BusinessRuleError, NotFound
from procure_to_pay.services.invoice_checks import routing_the_policy_demands, run_invoice_checks
from procure_to_pay.services.invoice_facts import InvoiceFacts
from procure_to_pay.services.purchase_orders import close_if_complete
from procure_to_pay.services.request_handling import PreparedRequest, money_text, paged_results, quantity_text
from procure_to_pay.services.suppliers import bank_changed_recently, existing_supplier, user_name
from procure_to_pay.settings import get_settings, today

# Checks that make READY FOR APPROVAL impossible, whatever anyone proposes. Price, quantity and maths
# failures are shown on the check cards and left to the people who decide.
CHECKS_THAT_BLOCK_APPROVAL = {"duplicates": "a duplicate", "gst": "a GST failure", "supplier_status": "a blocked supplier"}


def status_label(status: str) -> str:
    return status.replace("_", " ").upper()


def approvals_needed(invoice: Invoice) -> int:
    """Above INR 5,00,000 (including GST) two different Managers must approve (§AP-7.6)."""
    return 2 if invoice.total_amount > get_settings().high_value_invoice_threshold else 1


def approval_progress(session: Session, invoice: Invoice) -> dict:
    approvals = [approval for approval in invoice.approvals if approval.decision == "approved"]
    return {"needed": approvals_needed(invoice), "given": len(approvals),
            "approvals": [{"step": approval.approval_step, "approver": user_name(session, approval.approver_user_id),
                           "decided_at": approval.decided_at, "note": approval.note} for approval in approvals],
            "rejection": next(({"by": user_name(session, approval.approver_user_id), "note": approval.note,
                                "decided_at": approval.decided_at}
                               for approval in invoice.approvals if approval.decision == "rejected"), None)}


def blocking_problems(checks) -> list[str]:
    return [f"{CHECKS_THAT_BLOCK_APPROVAL[check.key]}: {'; '.join(check.problems) or check.summary}"
            for check in checks if not check.passed and check.key in CHECKS_THAT_BLOCK_APPROVAL]


# ------------------------------------------------------------------------------------- look-ups

def invoice_summary(invoice: Invoice) -> dict:
    return {"invoice_id": invoice.id, "invoice_number": invoice.invoice_number, "supplier_id": invoice.supplier_id,
            "supplier_name": invoice.supplier.name, "invoice_date": invoice.invoice_date,
            "po_number": invoice.po_number, "total_amount": money_text(invoice.total_amount),
            "due_date": invoice.due_date, "status": invoice.status}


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
        "approval_progress": approval_progress(session, invoice),
        "supplier_bank_changed_recently": bank_changed_recently(invoice.supplier),
        "file_name": invoice.file_name, "page_count": invoice.page_count,
        "recorded_via_channel": invoice.recorded_via_channel, "run_id": invoice.run_id,
        "recorded_from_request_id": invoice.recorded_from_request_id, "recorded_at": invoice.created_at,
    }


def search_invoices(session: Session, actor: Actor, text: str | None = None, supplier_id: str | None = None,
                    status: str | None = None, po_number: str | None = None, due_within_days: int | None = None,
                    overdue: bool = False, limit: int | None = None, offset: int | None = None) -> dict:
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
    if due_within_days is not None:
        query = query.where(Invoice.status.in_(UNPAID_STATUSES), Invoice.due_date >= today(),
                            Invoice.due_date <= today() + timedelta(days=int(due_within_days)))
    if overdue:
        query = query.where(Invoice.status.in_(UNPAID_STATUSES), Invoice.due_date < today())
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


def check_invoice(session: Session, actor: Actor, values: dict) -> dict:
    """Run every check on an invoice without recording anything: the check cards, and the status the
    policy demands. Agents use this to compare their own reasoning with the system's."""
    require(actor, Permission.VIEW_RECORDS)
    checks = run_invoice_checks(session, InvoiceFacts.from_values(values))
    status, rule = routing_the_policy_demands(checks)
    return {"status_the_policy_demands": status, "deciding_rule": rule, "checks": [check.to_dict() for check in checks],
            "ready_for_approval_is_blocked_by": blocking_problems(checks)}


# ------------------------------------------------------------------------------------- record_invoice

def prepare_record_invoice(session: Session, actor: Actor, values: dict) -> PreparedRequest:
    facts = InvoiceFacts.from_values(values.get("invoice") or values)
    supplier = existing_supplier(session, facts.supplier_id)
    routing_status = str(values.get("routing_status") or "").strip().lower()
    if routing_status not in ROUTING_STATUSES:
        raise BusinessRuleError(f"Propose one routing status: {', '.join(ROUTING_STATUSES)} (ap-policy.pdf §AP-7).")
    checks = run_invoice_checks(session, facts)
    if routing_status == InvoiceStatus.READY_FOR_APPROVAL and (problems := blocking_problems(checks)):
        raise BusinessRuleError("This invoice cannot be READY FOR APPROVAL because of " + " | ".join(problems) +
                                f". Propose the status the policy demands: "
                                f"{status_label(routing_the_policy_demands(checks)[0])}.")
    proposed = {"invoice": facts.to_values(), "routing_status": routing_status,
                "file_name": values.get("file_name"), "page_count": values.get("page_count"),
                "check_results": [check.to_dict() for check in checks]}
    return PreparedRequest(f"Record {facts.invoice_number} ({supplier.name}, {format_inr(facts.total_amount)}) as "
                           f"{status_label(routing_status)}", facts.invoice_number, proposed,
                           policy_citations=[cite(AP_POLICY, "AP-7.1")])


def apply_record_invoice(session: Session, request: ChangeRequest, decider: Actor) -> str:
    """Record the invoice. Everything is checked again: if, while the request waited, the invoice became
    a duplicate (or the supplier was blocked), it is recorded with the status the checks demand."""
    proposed = request.proposed_values
    facts = InvoiceFacts.from_values(proposed["invoice"], change_request_id=request.id)
    supplier = existing_supplier(session, facts.supplier_id)
    checks = run_invoice_checks(session, facts)
    status, note = proposed["routing_status"], ""
    citations = list(request.policy_citations or [])
    if status == InvoiceStatus.READY_FOR_APPROVAL and (problems := blocking_problems(checks)):
        status, rule = routing_the_policy_demands(checks)
        note = f" Re-checked on approval: {' | '.join(problems)}, so recorded as {status_label(status)}."
        citations.append(rule)
    elif status == InvoiceStatus.DUPLICATE and not any(c.key == "duplicates" and not c.passed for c in checks):
        note = " (No duplicate was found on re-check; recorded as proposed.)"
    invoice = Invoice(
        supplier_id=supplier.id, invoice_number=facts.invoice_number, invoice_date=facts.invoice_date,
        po_number=facts.po_number if facts.po_number and session.get(PurchaseOrder, facts.po_number) else None,
        supplier_gstin=facts.supplier_gstin, place_of_supply_state_code=facts.place_of_supply_state_code,
        subtotal=facts.subtotal, cgst_amount=facts.cgst_amount, sgst_amount=facts.sgst_amount,
        igst_amount=facts.igst_amount, total_amount=facts.total_amount,
        due_date=facts.invoice_date + timedelta(days=supplier.payment_terms_days), status=status,
        status_reason=(request.reason or "Recorded from an approved request.") + note,
        policy_citations=list(dict.fromkeys(citations)), check_results={"checks": [c.to_dict() for c in checks]},
        file_sha256=facts.file_sha256, file_name=proposed.get("file_name"), page_count=proposed.get("page_count"),
        recorded_via_channel=request.requested_via_channel, run_id=request.run_id, recorded_from_request_id=request.id)
    invoice.lines = [InvoiceLine(line_number=line.line_number, item_code=line.item_code, description=line.description,
                                 quantity=line.quantity, unit_price=line.unit_price, line_total=line.line_total)
                     for line in facts.lines]
    session.add(invoice)
    session.flush()
    close_if_complete(session, invoice.purchase_order)
    return f"Recorded as invoice #{invoice.id}, status {status_label(status)}.{note}"


# ------------------------------------------------------------------------------------- update_invoice_status

def check_status_change(session: Session, invoice: Invoice, new_status: str) -> None:
    if invoice.status not in ROUTING_STATUSES:
        raise BusinessRuleError(f"Invoice {invoice.invoice_number} is {status_label(invoice.status)}; its status can "
                                "no longer be changed.")
    if new_status not in ROUTING_STATUSES:
        raise BusinessRuleError(f"The new status must be one of: {', '.join(ROUTING_STATUSES)}. Only a Manager's "
                                "approval makes an invoice APPROVED (ap-policy.pdf §AP-10).")
    if new_status == invoice.status:
        raise BusinessRuleError(f"Invoice {invoice.invoice_number} is already {status_label(new_status)}.")
    if any(approval.decision == "approved" for approval in invoice.approvals):
        raise BusinessRuleError(f"A Manager has already given approval 1 of 2 on {invoice.invoice_number}; ask a "
                                "Manager to reject it instead of changing its status.")
    if new_status == InvoiceStatus.READY_FOR_APPROVAL:
        problems = blocking_problems(run_invoice_checks(session, InvoiceFacts.from_stored_invoice(invoice)))
        if problems:
            raise BusinessRuleError("It cannot be READY FOR APPROVAL because of " + " | ".join(problems) + ".")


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
    invoice.check_results = {"checks": [check.to_dict()
                                        for check in run_invoice_checks(session, InvoiceFacts.from_stored_invoice(invoice))]}
    return f"Invoice {invoice.invoice_number} is now {status_label(new_status)}."
