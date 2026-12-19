"""load_seed_data.py - put the demo company's data (company_data.py) into the Procure-to-Pay database.

Safe to run again: if the people already exist, the data is already loaded and nothing happens.
Everything is written in one transaction, so a failure half-way leaves the database empty, not half-full.

Run:  python -m procure_to_pay.seed_data.load_seed_data
"""

import logging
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
from procure_to_pay.services.invoice_facts import InvoiceFacts
from procure_to_pay.services.sign_in import set_demo_passwords
from procure_to_pay.settings import INDIA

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
        people[person["employee_code"]] = user
    session.flush()
    set_demo_passwords(session)
    return people


def load_suppliers_and_items(session: Session) -> None:
    for entry in data.SUPPLIERS:
        session.add(Supplier(
            id=entry["id"], name=entry["name"], gstin=entry["gstin"], pan=entry["pan"],
            state_code=entry["state_code"], state_name=entry["state_name"], address=entry["address"],
            contact_name=entry["contact_name"], contact_phone=entry["contact_phone"],
            contact_email=entry["contact_email"], bank_name=entry["bank_name"],
            bank_account_number=entry["bank_account_number"], bank_ifsc=entry["bank_ifsc"],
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
    procurement, manager = people[data.PROCUREMENT], people[data.MANAGER]
    for po_number, supplier_id, order_date, ordered, status in data.PURCHASE_ORDERS:
        ordered_on = date.fromisoformat(order_date)
        purchase_order = PurchaseOrder(
            po_number=po_number, supplier_id=supplier_id, order_date=ordered_on,
            expected_delivery_date=ordered_on + timedelta(days=7),
            delivery_location=data.RECEIVING_LOCATIONS.get(supplier_id, "Stores - Pune"),
            status=status, created_by_user_id=procurement.id, approved_by_user_id=manager.id,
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
            received_at_location=purchase_order.delivery_location, recorded_by_user_id=people[data.PROCUREMENT].id,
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
    invoice = Invoice(
        supplier_id=facts.supplier_id, invoice_number=facts.invoice_number, invoice_date=facts.invoice_date,
        po_number=facts.po_number, currency=data.CURRENCY, supplier_gstin=facts.supplier_gstin,
        place_of_supply_state_code=facts.place_of_supply_state_code, subtotal=facts.subtotal,
        cgst_amount=facts.cgst_amount, sgst_amount=facts.sgst_amount, igst_amount=facts.igst_amount,
        total_amount=facts.total_amount, status=status, status_reason=reason,
        policy_citations=_citations_in(reason), check_results={},
        file_name=f"{facts.invoice_number.replace('/', '-')}.pdf", page_count=1, recorded_via_channel=Channel.PAGE,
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


def load_invoice_history(session: Session) -> None:
    for entry in sorted(data.INVOICE_HISTORY, key=lambda history: (history["status"] == "duplicate",
                                                                    history["invoice"]["invoice_date"])):
        values = entry["invoice"]
        recorded_on = at(date.fromisoformat(values["invoice_date"]) + timedelta(days=1), 12)
        if entry["status"] == "duplicate":
            recorded_on = at("2026-11-20", 11, 40)  # the second copy arrived a month later
        reason = entry["reason"] or "PO, goods receipt, prices, quantities and arithmetic all match; approved " \
                                    "by the AP Manager (ap-policy.pdf §AP-7.1)."
        block_suppliers_as_on(session, recorded_on.date())
        _store_invoice(session, values, entry["status"], reason, recorded_on)
    block_suppliers_as_on(session, date(2026, 12, 31))
    session.flush()



def _request(session: Session, people: dict[str, User], request_type: str, summary: str, target: str,
             proposed: dict, requested_by: str, requested_at: datetime, *, previous: dict | None = None,
             reason: str = "", citations: list[str] | None = None, channel: str = Channel.MCP,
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
    applied, procurement, manager = ChangeRequestStatus.APPLIED, data.PROCUREMENT, data.MANAGER

    # ---- decided in the past
    narmada = data.supplier("SUP-007")
    _request(session, people, ChangeRequestType.UPDATE_SUPPLIER_STATUS, "Block Narmada Lubricants & Chemicals Pvt Ltd",
             "SUP-007", {"supplier_id": "SUP-007", "new_status": "blocked", "status_reason": narmada["status_reason"]},
             procurement, at("2026-11-05", 10, 5), previous={"status": "active"},
             reason="GST portal shows the registration as cancelled.", citations=["ap-policy.pdf §AP-7.8"],
             decided_by=manager, decided_at=at("2026-11-05", 12, 30), status=applied, result_summary="SUP-007 blocked")
    _request(session, people, ChangeRequestType.UPDATE_PURCHASE_ORDER_STATUS,
             "PO-0919 (Narmada): OPEN → CANCELLED", "PO-0919",
             {"po_number": "PO-0919", "new_status": "cancelled"}, procurement, at("2026-11-05", 10, 20),
             previous={"status": "open"}, reason=data.CANCELLED_PURCHASE_ORDER_NOTES["PO-0919"],
             citations=["ap-policy.pdf §AP-7.8"], decided_by=manager, decided_at=at("2026-11-05", 12, 35),
             status=applied, result_summary="PO-0919 cancelled")
    _request(session, people, ChangeRequestType.RECORD_INVOICE, "Record VTE-INV-0874 (Voltway) as READY FOR APPROVAL",
             "VTE-INV-0874", {"invoice": {"supplier_id": "SUP-004", "invoice_number": "VTE-INV-0874"}},
             data.SECOND_ANALYST, at("2026-10-17", 11, 5), reason="Keyed twice by mistake.",
             decided_by=manager, decided_at=at("2026-10-17", 11, 30), status=ChangeRequestStatus.REJECTED,
             decision_note="Already recorded from the scanned copy; this was a second manual entry.",
             result_summary="Rejected: nothing was changed.")

    # ---- waiting for the Manager on the agent page's Approvals view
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
             procurement, at("2026-12-17", 11, 0), reason="Monthly fastener replenishment at contract prices.",
             citations=["contract-ironclad.pdf §3.1"])
    new_supplier = dict(data.PENDING_NEW_SUPPLIER)
    _request(session, people, ChangeRequestType.CREATE_SUPPLIER, f"New supplier: {new_supplier['name']}",
             new_supplier["id"], {"supplier": new_supplier}, procurement, at("2026-12-16", 14, 20),
             reason="Second source for M8 fasteners; GST certificate, PAN and bank letter received.")
    for pending in data.PENDING_INVOICE_REQUESTS:
        facts = InvoiceFacts.from_values(pending["invoice"])
        _request(
            session, people, ChangeRequestType.RECORD_INVOICE,
            f"Record {facts.invoice_number} ({data.supplier(facts.supplier_id)['name']}) as "
            f"{pending['status'].replace('_', ' ').upper()}", facts.invoice_number,
            {"invoice": facts.to_values(), "routing_status": pending["status"]}, pending["requested_by"],
            at("2026-12-19", 9, 31) if pending["channel"] == Channel.AGENT else at("2026-12-19", 8, 5),
            reason=pending["reason"], citations=pending["citations"], channel=pending["channel"],
            agent_name=pending["agent_name"], run_id=pending["run_id"])
    session.flush()


def record_demo_history(session: Session) -> None:
    """The audit lines the demo's past would have left: who asked for and decided each change, and
    who approved or rejected each invoice, at the moment it happened. Written once."""
    if session.scalar(select(AuditEvent.id).where(AuditEvent.details["source"].astext == "demo history").limit(1)):
        return
    people = {user.id: user for user in session.scalars(select(User))}
    manager = session.scalar(select(User).where(User.employee_code == data.MANAGER))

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
    for invoice in session.scalars(select(Invoice).where(Invoice.status == "approved").order_by(Invoice.invoice_date)):
        line(manager.id, at(invoice.invoice_date + timedelta(days=3), 10, 30), "invoice_approved", "approve invoice",
             invoice.invoice_number, {"invoice_id": invoice.id})


def top_up_existing_data(session: Session) -> None:
    """Fill in what may be missing on a database loaded earlier: the items' contract prices and the
    demo history in the audit log. Values already there are never overwritten."""
    for item in session.scalars(select(Item).where(Item.agreed_unit_price.is_(None))):
        if item.item_code in data.ITEMS:
            item.agreed_unit_price = data.ITEMS[item.item_code]["agreed_unit_price"]
    set_demo_passwords(session, only_missing=True)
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
        load_invoice_history(session)
        load_change_requests(session, people)
        top_up_existing_data(session)
    logger.info("demo data loaded")
    return True


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    load_everything()
