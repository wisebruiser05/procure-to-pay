"""load_seed_data.py - put the demo company's data (company_data.py) into the Procure-to-Pay database.

Safe to run again: if the people already exist, the data is already loaded and nothing happens.
Everything is written in one transaction, so a failure half-way leaves the database empty, not half-full.

Run:  python -m procure_to_pay.seed_data.load_seed_data
"""

import logging
import secrets
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import (
    AuditEvent,
    ChangeRequest,
    ChangeRequestStatus,
    ChangeRequestType,
    Channel,
    GoodsReceipt,
    GoodsReceiptLine,
    Invoice,
    InvoiceApproval,
    InvoiceLine,
    Item,
    PurchaseOrder,
    PurchaseOrderLine,
    Supplier,
    User,
)
from procure_to_pay.audit import audit_log
from procure_to_pay.seed_data import company_data as data
from procure_to_pay.services.access_control import Actor
from procure_to_pay.services.invoice_checks import run_invoice_checks
from procure_to_pay.services.invoice_facts import InvoiceFacts
from procure_to_pay.services.users_and_api_keys import hash_password, password_problems
from procure_to_pay.settings import INDIA, get_settings

logger = logging.getLogger("procure_to_pay.seed")


def at(day: str | date, hour: int = 11, minute: int = 0) -> datetime:
    """A moment on a given day, Indian time."""
    day = date.fromisoformat(day) if isinstance(day, str) else day
    return datetime.combine(day, time(hour, minute), tzinfo=INDIA)


def already_loaded(session: Session) -> bool:
    return session.scalar(select(func.count()).select_from(User)) > 0


def load_people(session: Session) -> dict[str, User]:
    people = {}
    for person in data.USERS:
        user = User(**person, created_at=at("2026-04-01", 9))
        session.add(user)
        people[person["username"]] = user
    session.flush()
    return people


def load_suppliers_and_items(session: Session) -> None:
    for entry in data.SUPPLIERS:
        changed_on = entry.get("bank_details_changed_at")
        session.add(Supplier(
            id=entry["id"], name=entry["name"], gstin=entry["gstin"], pan=entry["pan"],
            state_code=entry["state_code"], state_name=entry["state_name"], address=entry["address"],
            contact_name=entry["contact_name"], contact_phone=entry["contact_phone"],
            contact_email=entry["contact_email"], bank_name=entry["bank_name"],
            bank_account_number=entry["bank_account_number"], bank_ifsc=entry["bank_ifsc"],
            bank_details_verified_at=at(changed_on or "2026-04-01", 10),
            bank_details_changed_at=at(changed_on, 10) if changed_on else None,
            payment_terms_days=entry["payment_terms_days"], contract_document=entry["contract_document"],
            # Every supplier starts active; Narmada is blocked later, on the day it happened (see below).
            status="active", status_reason="",
            created_at=at("2026-04-01", 10),
        ))
    session.flush()
    for item in data.ITEMS.values():
        session.add(Item(item_code=item["item_code"], description=item["description"],
                         unit_of_measure=item["unit_of_measure"], hsn_code=item["hsn_code"],
                         gst_rate_percent=item["gst_rate_percent"], supplier_id=item["supplier_id"],
                         agreed_unit_price=item["agreed_unit_price"]))
    session.flush()


def load_purchase_orders(session: Session, people: dict[str, User]) -> None:
    procurement = people["neha.kulkarni"]
    managers = [people["ravi.shah"], people["meera.pillai"]]
    for position, (po_number, supplier_id, order_date, ordered, status) in enumerate(data.PURCHASE_ORDERS):
        ordered_on = date.fromisoformat(order_date)
        purchase_order = PurchaseOrder(
            po_number=po_number, supplier_id=supplier_id, order_date=ordered_on,
            expected_delivery_date=ordered_on + timedelta(days=7),
            delivery_location=data.RECEIVING_LOCATIONS.get(supplier_id, "Stores - Pune"),
            status=status, created_by_user_id=procurement.id, approved_by_user_id=managers[position % 2].id,
            notes=data.CANCELLED_PURCHASE_ORDER_NOTES.get(po_number, ""), created_at=at(ordered_on, 10),
        )
        purchase_order.lines = [PurchaseOrderLine(**line) for line in data.purchase_order_lines(supplier_id, ordered)]
        session.add(purchase_order)
    session.flush()


def load_goods_receipts(session: Session, people: dict[str, User]) -> None:
    for grn_number, po_number, received_date, received_quantities in data.GOODS_RECEIPTS:
        purchase_order = session.get(PurchaseOrder, po_number)
        receipt = GoodsReceipt(
            grn_number=grn_number, po_number=po_number, received_date=date.fromisoformat(received_date),
            received_at_location=purchase_order.delivery_location, recorded_by_user_id=people["neha.kulkarni"].id,
            notes="Partial delivery" if received_quantities else "", created_at=at(received_date, 15),
        )
        receipt.lines = [
            GoodsReceiptLine(item_code=line.item_code,
                             quantity_received=Decimal((received_quantities or {}).get(line.item_code, line.quantity)))
            for line in purchase_order.lines
        ]
        session.add(receipt)
    session.flush()


def _store_invoice(session: Session, values: dict, status: str, reason: str, recorded_on: datetime) -> Invoice:
    facts = InvoiceFacts.from_values(values)
    checks = run_invoice_checks(session, facts)  # what the system sees at the moment of recording
    invoice = Invoice(
        supplier_id=facts.supplier_id, invoice_number=facts.invoice_number, invoice_date=facts.invoice_date,
        po_number=facts.po_number, currency=data.CURRENCY, supplier_gstin=facts.supplier_gstin,
        place_of_supply_state_code=facts.place_of_supply_state_code, subtotal=facts.subtotal,
        cgst_amount=facts.cgst_amount, sgst_amount=facts.sgst_amount, igst_amount=facts.igst_amount,
        total_amount=facts.total_amount, due_date=data.due_date(values), status=status, status_reason=reason,
        policy_citations=_citations_in(reason), check_results={"checks": [check.to_dict() for check in checks]},
        file_name=f"{facts.invoice_number.replace('/', '-')}.pdf", page_count=1, recorded_via_channel=Channel.SCREEN,
        created_at=recorded_on, updated_at=recorded_on,
    )
    invoice.lines = [InvoiceLine(line_number=line.line_number, item_code=line.item_code,
                                 description=line.description, quantity=line.quantity,
                                 unit_price=line.unit_price, line_total=line.line_total) for line in facts.lines]
    session.add(invoice)
    session.flush()
    return invoice


def _citations_in(text: str) -> list[str]:
    """Pull 'file.pdf §RULE-1.2' citations out of a sentence; bare '(§AP-7.3)' refers to the AP policy."""
    import re

    citations = re.findall(r"([\w-]+\.pdf) §([\w.-]+[\w])", text)
    found = [f"{document} §{rule}" for document, rule in citations]
    found += [f"ap-policy.pdf §{rule}" for rule in re.findall(r"\(§([\w.-]+[\w])\)", text)]
    return list(dict.fromkeys(found))


NARMADA_BLOCKED_ON = date(2026, 11, 5)


def block_suppliers_as_on(session: Session, day: date) -> None:
    """Replay history in order: from 5 Nov 2026 the supplier master shows Narmada as blocked."""
    for entry in data.SUPPLIERS:
        if entry["status"] == "blocked" and day >= NARMADA_BLOCKED_ON:
            supplier = session.get(Supplier, entry["id"])
            supplier.status, supplier.status_reason = "blocked", entry["status_reason"]
    session.flush()


def load_invoice_history(session: Session, people: dict[str, User]) -> None:
    for entry in sorted(data.INVOICE_HISTORY, key=lambda history: (history["status"] == "duplicate",
                                                                    history["invoice"]["invoice_date"])):
        values = entry["invoice"]
        recorded_on = at(date.fromisoformat(values["invoice_date"]) + timedelta(days=1), 12)
        if entry["status"] == "duplicate":
            recorded_on = at("2026-11-20", 11, 40)  # the second copy arrived a month later
        reason = entry["reason"] or "PO, goods receipt, prices, quantities, arithmetic and GST all match " \
                                    "(ap-policy.pdf §AP-7.1)."
        block_suppliers_as_on(session, recorded_on.date())
        invoice = _store_invoice(session, values, entry["status"], reason, recorded_on)
        for step, username in enumerate(entry["approvers"], start=1):
            session.add(InvoiceApproval(invoice_id=invoice.id, approver_user_id=people[username].id,
                                        approval_step=step, decision="approved",
                                        note="Checked against PO, GRN and contract.",
                                        decided_at=_approval_moment(values, entry, step)))
        if entry["status"] == "rejected":
            session.add(InvoiceApproval(invoice_id=invoice.id, approver_user_id=people["meera.pillai"].id,
                                        approval_step=1, decision="rejected", note=reason,
                                        decided_at=at("2026-11-14", 15, 5)))
    block_suppliers_as_on(session, date(2026, 12, 31))
    session.flush()


def _approval_moment(values: dict, entry: dict, step: int) -> datetime:
    if values["invoice_number"] == "GFP-INV-3290":
        return at("2026-12-18", 9, 14)  # approval 1 of 2, the second is still waiting
    return at(date.fromisoformat(values["invoice_date"]) + timedelta(days=2 + step), 10, 30)


def _request(session: Session, people: dict[str, User], request_type: str, summary: str, target: str,
             proposed: dict, requested_by: str, requested_at: datetime, *, previous: dict | None = None,
             reason: str = "", citations: list[str] | None = None, channel: str = Channel.SCREEN,
             agent_name: str | None = None, run_id: str | None = None, decided_by: str | None = None,
             decided_at: datetime | None = None, status: str = ChangeRequestStatus.PENDING,
             decision_note: str = "", result_summary: str = "") -> ChangeRequest:
    request = ChangeRequest(
        request_type=request_type, status=status, summary=summary, target_reference=target,
        proposed_values=proposed, previous_values=previous or {}, reason=reason,
        policy_citations=citations or [], requested_by_user_id=people[requested_by].id,
        requested_via_channel=channel, agent_name=agent_name, run_id=run_id, requested_at=requested_at,
        decided_by_user_id=people[decided_by].id if decided_by else None, decided_at=decided_at,
        decision_note=decision_note, result_summary=result_summary,
    )
    session.add(request)
    session.flush()
    return request


def load_change_requests(session: Session, people: dict[str, User]) -> None:
    applied = ChangeRequestStatus.APPLIED
    # ---- decided in the past (shown under "Decided")
    narmada = data.supplier("SUP-007")
    _request(session, people, ChangeRequestType.UPDATE_SUPPLIER, "Block Narmada Lubricants & Chemicals Pvt Ltd",
             "SUP-007", {"supplier_id": "SUP-007", "changes": {"status": "blocked",
                                                               "status_reason": narmada["status_reason"]}},
             "neha.kulkarni", at("2026-11-05", 10, 5), previous={"changes": {"status": "active", "status_reason": ""}},
             reason="GST portal shows the registration as cancelled.",
             citations=["supplier-master-data-policy.pdf §SM-6.2"], decided_by="ravi.shah",
             decided_at=at("2026-11-05", 12, 30), status=applied, result_summary="SUP-007 blocked")
    _request(session, people, ChangeRequestType.CANCEL_PURCHASE_ORDER, "Cancel PO-0919 (Narmada, supplier blocked)",
             "PO-0919", {"po_number": "PO-0919", "reason": data.CANCELLED_PURCHASE_ORDER_NOTES["PO-0919"]},
             "neha.kulkarni", at("2026-11-05", 10, 20), previous={"status": "open"},
             citations=["procurement-policy.pdf §PR-4.1", "supplier-master-data-policy.pdf §SM-6.3"],
             decided_by="ravi.shah", decided_at=at("2026-11-05", 12, 35), status=applied,
             result_summary="PO-0919 cancelled")
    pune = data.supplier("SUP-006")
    _request(session, people, ChangeRequestType.CHANGE_SUPPLIER_BANK_ACCOUNT,
             "Pune Precision Tools LLP: new bank account", "SUP-006",
             {"supplier_id": "SUP-006", "bank_name": pune["bank_name"],
              "bank_account_number": pune["bank_account_number"], "bank_ifsc": pune["bank_ifsc"],
              "verification": {"called_by": "Neha Kulkarni", "phone_number": pune["contact_phone"],
                               "called_at": "2026-12-09T14:40:00+05:30",
                               "notes": "Spoke to Sneha Deshpande; confirmed the move to Kotak Mahindra Bank."}},
             "neha.kulkarni", at("2026-12-09", 15, 10),
             previous={"bank_name": "Saraswat Co-op Bank, Chakan", "bank_account_number": "019200100045821",
                       "bank_ifsc": "SRCB0000192"},
             citations=["supplier-master-data-policy.pdf §SM-4.1", "supplier-master-data-policy.pdf §SM-4.3"],
             decided_by="meera.pillai", decided_at=at("2026-12-10", 10, 0), status=applied,
             result_summary="SUP-006 bank account updated")
    _request(session, people, ChangeRequestType.RECORD_INVOICE, "Record VTE-INV-0874 (Voltway) as READY FOR APPROVAL",
             "VTE-INV-0874", {"invoice": {"supplier_id": "SUP-004", "invoice_number": "VTE-INV-0874"}},
             "vikram.joshi", at("2026-10-17", 11, 5), reason="Keyed twice by mistake.",
             decided_by="asha.rao", decided_at=at("2026-10-17", 11, 30), status=ChangeRequestStatus.REJECTED,
             decision_note="Already recorded from the scanned copy; this was a second manual entry.",
             result_summary="rejected, nothing was written")

    # ---- waiting in the approvals queue
    voltway = data.supplier("SUP-004")
    bank = data.PENDING_BANK_CHANGE
    _request(session, people, ChangeRequestType.CHANGE_SUPPLIER_BANK_ACCOUNT,
             "Voltway Electronics Pvt Ltd: new bank account", "SUP-004",
             {"supplier_id": "SUP-004", "bank_name": bank["new_bank_name"],
              "bank_account_number": bank["new_bank_account_number"], "bank_ifsc": bank["new_bank_ifsc"],
              "verification": {"called_by": bank["verification_called_by"],
                               "phone_number": bank["verification_phone_number"],
                               "called_at": bank["verification_called_at"], "notes": bank["verification_notes"]}},
             "neha.kulkarni", at("2026-12-18", 16, 35),
             previous={"bank_name": voltway["bank_name"], "bank_account_number": voltway["bank_account_number"],
                       "bank_ifsc": voltway["bank_ifsc"]},
             reason="Supplier letter VE/ACC/2026/112 dated 15 Dec 2026.",
             citations=["supplier-master-data-policy.pdf §SM-4.1", "supplier-master-data-policy.pdf §SM-4.2"])

    po_number, supplier_id, order_date, ordered = data.PENDING_PURCHASE_ORDER
    lines = data.purchase_order_lines(supplier_id, ordered)
    total = sum((line["quantity"] * line["unit_price"] for line in lines), Decimal("0"))
    _request(session, people, ChangeRequestType.CREATE_PURCHASE_ORDER,
             f"New {po_number} for Ironclad Industrial Parts Ltd, INR {total:,.2f} before GST", po_number,
             {"purchase_order": {"po_number": po_number, "supplier_id": supplier_id, "order_date": order_date,
                                 "expected_delivery_date": "2026-12-28", "delivery_location": "Stores - Pune",
                                 "notes": "Monthly fastener replenishment.",
                                 "lines": [{"item_code": line["item_code"], "quantity": str(line["quantity"]),
                                            "unit_price": str(line["unit_price"])} for line in lines]}},
             "neha.kulkarni", at("2026-12-17", 11, 0),
             citations=["procurement-policy.pdf §PR-3.1", "procurement-policy.pdf §PR-3.2"])

    new_supplier = {key: value for key, value in data.PENDING_NEW_SUPPLIER.items()}
    _request(session, people, ChangeRequestType.CREATE_SUPPLIER, f"New supplier: {new_supplier['name']}",
             new_supplier["id"], {"supplier": new_supplier}, "neha.kulkarni", at("2026-12-16", 14, 20),
             reason="Second source for M8 fasteners; GST certificate, PAN and bank letter received.",
             citations=["supplier-master-data-policy.pdf §SM-2.1", "supplier-master-data-policy.pdf §SM-2.2"])

    for pending in data.PENDING_INVOICE_REQUESTS:
        facts = InvoiceFacts.from_values(pending["invoice"])
        request = _request(
            session, people, ChangeRequestType.RECORD_INVOICE,
            f"Record {facts.invoice_number} ({data.supplier(facts.supplier_id)['name']}) as "
            f"{pending['status'].replace('_', ' ').upper()}", facts.invoice_number,
            {"invoice": facts.to_values(), "routing_status": pending["status"]}, pending["requested_by"],
            at("2026-12-19", 9, 31) if pending["channel"] == Channel.AGENT else at("2026-12-19", 8, 5),
            reason=pending["reason"], citations=pending["citations"], channel=pending["channel"],
            agent_name=pending["agent_name"], run_id=pending["run_id"])
        facts.change_request_id = request.id
        request.proposed_values = {**request.proposed_values,
                                   "check_results": [check.to_dict() for check in run_invoice_checks(session, facts)]}
    session.flush()


def demo_password() -> str:
    """The demo people's password: from .env, or a random one printed once in the log."""
    chosen = get_settings().demo_user_password
    if chosen:
        if problems := password_problems(chosen):
            raise ValueError(f"PROCURE_TO_PAY_DEMO_USER_PASSWORD needs {' and '.join(problems)}.")
        return chosen
    generated = f"Demo-{secrets.token_urlsafe(8)}9"
    logger.warning("No PROCURE_TO_PAY_DEMO_USER_PASSWORD in .env, so the demo people (%s) got this password: %s",
                   ", ".join(person["username"] for person in data.USERS), generated)
    return generated


def record_demo_history(session: Session) -> None:
    """The audit lines the demo's past would have left: who asked for and decided each change, and
    who approved or rejected each invoice, at the moment it happened. Written once."""
    if session.scalar(select(AuditEvent.id).where(AuditEvent.details["source"].astext == "demo history").limit(1)):
        return
    people = {user.id: user for user in session.scalars(select(User))}

    def line(user_id, when, event_type, action, target, details):
        actor = Actor.from_user(people[user_id]) if user_id in people else None
        event = audit_log._event(actor, event_type, action, "success", target, {**details, "source": "demo history"},
                                 None)
        event.occurred_at = when
        session.add(event)

    for request in session.scalars(select(ChangeRequest).order_by(ChangeRequest.requested_at)):
        line(request.requested_by_user_id, request.requested_at, "change_requested", f"request {request.request_type}",
             request.target_reference, {"request_id": request.id, "summary": request.summary})
        if request.decided_at:
            line(request.decided_by_user_id, request.decided_at, "request_decided",
                 "approve request" if request.status == ChangeRequestStatus.APPLIED else "reject request",
                 request.target_reference, {"request_id": request.id, "result": request.result_summary})
    for approval in session.scalars(select(InvoiceApproval).order_by(InvoiceApproval.decided_at)):
        line(approval.approver_user_id, approval.decided_at,
             "invoice_approved" if approval.decision == "approved" else "invoice_rejected",
             "approve invoice" if approval.decision == "approved" else "reject invoice",
             approval.invoice.invoice_number, {"invoice_id": approval.invoice_id, "step": approval.approval_step})


def top_up_existing_data(session: Session) -> None:
    """Fill in what later phases added, on a database loaded by an earlier phase: the demo people's
    passwords and the items' contract prices. Values already there are never overwritten."""
    without_password = [user for user in session.scalars(select(User).where(User.password_hash.is_(None)))
                        if user.username in {person["username"] for person in data.USERS}]
    if without_password:
        shared_hash = hash_password(demo_password())
        for user in without_password:
            user.password_hash = shared_hash
    for item in session.scalars(select(Item).where(Item.agreed_unit_price.is_(None))):
        if item.item_code in data.ITEMS:
            item.agreed_unit_price = data.ITEMS[item.item_code]["agreed_unit_price"]
    record_demo_history(session)


def load_everything() -> bool:
    """Load the demo data if it is not there yet. Returns True when data was loaded."""
    with database_session() as session:
        if already_loaded(session):
            top_up_existing_data(session)
            logger.info("demo data already loaded, nothing to do")
            return False
        people = load_people(session)
        load_suppliers_and_items(session)
        load_purchase_orders(session, people)
        load_goods_receipts(session, people)
        load_invoice_history(session, people)
        load_change_requests(session, people)
        top_up_existing_data(session)
    logger.info("demo data loaded")
    return True


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    load_everything()
