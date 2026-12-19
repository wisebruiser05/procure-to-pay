"""load_seed_data.py - put the demo company's data (company_data.py) into the Procure-to-Pay database.

Loads the people (with the demo password, hashed), suppliers, items, purchase orders, goods receipts,
and every invoice's STORY: the invoice itself, the change requests that recorded and later released
it, and the audit lines a real run would have left (the agent's steps, the Analyst sending it, the
Manager's decision), each at the moment it happened.

Safe to run again: if the people already exist, the data is already loaded and nothing happens.
Everything is written in one transaction, so a failure half-way leaves the database empty, not half-full.

Run:  python -m procure_to_pay.seed_data.load_seed_data
"""

import logging
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from procure_to_pay.audit import audit_log
from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import (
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
from procure_to_pay.formatting import format_inr
from procure_to_pay.seed_data import busy_months
from procure_to_pay.seed_data import company_data as data
from procure_to_pay.services.access_control import Actor
from procure_to_pay.services.invoice_facts import InvoiceFacts
from procure_to_pay.services.sign_in import set_demo_passwords
from procure_to_pay.settings import INDIA

logger = logging.getLogger("procure_to_pay.seed")
SUPPLIER_BLOCKED_ON = {"SUP-007": "2026-11-05", "SUP-014": "2026-12-03"}


def at(day: str | date, hour: int = 11, minute: int = 0) -> datetime:
    """A moment on a given day, Indian time."""
    day = date.fromisoformat(day) if isinstance(day, str) else day
    return datetime.combine(day, time(hour, minute), tzinfo=INDIA)


def already_loaded(session: Session) -> bool:
    return session.scalar(select(func.count()).select_from(User)) > 0


def load_people(session: Session) -> dict[str, User]:
    people = {}
    for person in data.USERS:
        joined = "2026-08-03" if person["employee_code"] == data.THIRD_ANALYST else "2026-04-01"
        user = User(**person, created_at=at(joined, 9))
        session.add(user)
        people[person["employee_code"]] = user
    session.flush()
    set_demo_passwords(session)
    return people


def load_suppliers_and_items(session: Session) -> None:
    for entry in data.SUPPLIERS:
        blocked_on = SUPPLIER_BLOCKED_ON.get(entry["id"])
        session.add(Supplier(
            id=entry["id"], name=entry["name"], gstin=entry["gstin"], pan=entry["pan"],
            state_code=entry["state_code"], state_name=entry["state_name"], address=entry["address"],
            contact_name=entry["contact_name"], contact_phone=entry["contact_phone"],
            contact_email=entry["contact_email"], bank_name=entry["bank_name"],
            bank_account_number=entry["bank_account_number"], bank_ifsc=entry["bank_ifsc"],
            payment_terms_days=entry["payment_terms_days"], contract_document=entry["contract_document"],
            status=entry["status"], status_reason=entry.get("status_reason", ""),
            created_at=at("2026-04-01", 10), updated_at=at(blocked_on, 12, 30) if blocked_on else at("2026-04-01", 10),
        ))
    session.flush()
    for item in data.ITEMS.values():
        session.add(Item(item_code=item["item_code"], description=item["description"],
                         unit_of_measure=item["unit_of_measure"], hsn_code=item["hsn_code"],
                         gst_rate_percent=item["gst_rate_percent"], supplier_id=item["supplier_id"],
                         agreed_unit_price=item["agreed_unit_price"]))
    session.flush()


def load_purchase_orders(session: Session, people: dict[str, User]) -> None:
    manager = people[data.MANAGER]
    for po_number, supplier_id, order_date, ordered, status in data.PURCHASE_ORDERS:
        ordered_on = date.fromisoformat(order_date)
        purchase_order = PurchaseOrder(
            po_number=po_number, supplier_id=supplier_id, order_date=ordered_on,
            expected_delivery_date=ordered_on + timedelta(days=7),
            delivery_location=data.RECEIVING_LOCATIONS.get(supplier_id, "Stores - Pune"),
            status=status, created_by_user_id=people[data.BUYER_OF.get(po_number, data.PROCUREMENT)].id,
            approved_by_user_id=manager.id, notes=data.CANCELLED_PURCHASE_ORDER_NOTES.get(po_number, ""),
            created_at=at(ordered_on, 10),
        )
        purchase_order.lines = [PurchaseOrderLine(**line) for line in data.purchase_order_lines(supplier_id, ordered)]
        session.add(purchase_order)
    session.flush()


def load_goods_receipts(session: Session, people: dict[str, User]) -> None:
    for grn_number, po_number, received_date, received_quantities in data.GOODS_RECEIPTS:
        purchase_order = session.get(PurchaseOrder, po_number)
        receipt = GoodsReceipt(
            grn_number=grn_number, po_number=po_number, received_date=date.fromisoformat(received_date),
            received_at_location=purchase_order.delivery_location,
            recorded_by_user_id=people[data.BUYER_OF.get(po_number, data.PROCUREMENT)].id,
            notes="Partial delivery" if received_quantities else "", created_at=at(received_date, 15),
        )
        # Every line ordered, or only the lines that arrived in this delivery.
        receipt.lines = [
            GoodsReceiptLine(item_code=line.item_code,
                             quantity_received=Decimal((received_quantities or {}).get(line.item_code, line.quantity)))
            for line in purchase_order.lines if received_quantities is None or line.item_code in received_quantities
        ]
        session.add(receipt)
    session.flush()


# ------------------------------------------------------------------------------------- audit lines


class History:
    """Writes audit lines as they would have been written at the time (masked, append-only)."""

    def __init__(self, session: Session, people: dict[str, User]):
        self.session, self.people = session, people

    def line(self, when: datetime, employee_code: str | None, event_type: str, action: str, *, channel: str,
             agent_name: str | None = None, run_id: str | None = None, target: str = "", details: dict | None = None,
             outcome: str = "success") -> None:
        user = self.people.get(employee_code) if employee_code else None
        actor = Actor.from_user(user, channel, agent_name, run_id) if user else None
        event = audit_log._event(actor, event_type, action, outcome, target, details, channel)
        event.occurred_at = when
        self.session.add(event)

    def request_lines(self, request: ChangeRequest, requester: str, decider: str | None) -> None:
        """'asked' and 'decided', the two lines every change request leaves."""
        self.line(request.requested_at, requester, "change_requested", f"request {request.request_type}",
                  channel=request.requested_via_channel, agent_name=request.agent_name, run_id=request.run_id,
                  target=request.target_reference,
                  details={"request_id": request.id, "summary": request.summary, "reason": request.reason})
        if request.decided_at and decider:
            approved = request.status == ChangeRequestStatus.APPLIED
            self.line(request.decided_at, decider, "request_decided", "approve request" if approved else "reject request",
                      channel=Channel.PAGE, target=request.target_reference,
                      details={"request_id": request.id, "request_type": request.request_type,
                               "result": request.result_summary, "note": request.decision_note,
                               "requested_via": request.requested_via_channel, "agent_name": request.agent_name})

    def agent_run(self, story: dict) -> None:
        """The steps of the agent run that read this invoice, a few seconds apart, as the agents word them."""
        reading, invoice = story["reading"], story["invoice"]
        if not reading:
            return
        analyst, run_id, start = story["analyst"], story["run_id"], story["uploaded_at"]
        failed = [check["name"] for check in story["checks"] if not check["passed"]]
        pages = reading["pages"]
        seconds = 3 + reading["duration_ms"] // 1000
        steps = [
            (0, "supervisor", f"file accepted: {reading['kind']}, {pages} page{'s' * (pages > 1)}",
             {"bytes": 41000 + 23000 * pages + 97 * len(invoice["lines"])}),
            (2, "intake", "model call", {"model": reading["model"], "tokens": reading["tokens"], "attempt": 1,
                                         "duration_ms": reading["duration_ms"]}),
            (seconds, "intake", reading["how"], {"lines": len(invoice["lines"]), "pages": pages}),
            (seconds, "intake", "maths proof failed" if "Invoice maths" in failed else "maths proof passed",
             {"issues": [problem for check in story["checks"] if check["name"] == "Invoice maths"
                         for problem in check["problems"]]}),
        ]
        for offset, path, target in ((2, "GET /api/v1/purchase-orders/{po_number}", invoice["po_number"]),
                                     (3, "GET /api/v1/purchase-orders/{po_number}/goods-receipts", invoice["po_number"]),
                                     (4, "GET /api/v1/suppliers/{supplier_id}", invoice["supplier_id"])):
            steps.append((seconds + offset, "matching", ("api_call", path, target), {"status_code": 200}))
        seconds += 5
        steps.append((seconds, "matching", f"{len(story['checks'])} checks, {len(failed)} failed",
                      {"po_number": invoice["po_number"], "failed": failed}))
        if failed:
            steps.append((seconds + 2, "exceptions", "model call", {"model": busy_months.TEXT_MODEL,
                                                                    "tokens": 1900 + 60 * len(invoice["lines"]),
                                                                    "attempt": 1, "duration_ms": 1400}))
            steps.append((seconds + 4, "exceptions", f"explained {len(failed)} failed check" + "s" * (len(failed) > 1), {}))
            seconds += 4
        steps.append((seconds + 1, "supervisor", f"proposed: {story['proposed'].replace('_', ' ')}",
                      {"rule": story["citations"][0], "total": str(invoice["total"])}))
        for offset, agent, step, details in steps:
            when = start + timedelta(seconds=offset)
            if isinstance(step, tuple):
                _, path, target = step
                self.line(when, analyst, "api_call", path, channel=Channel.AGENT, agent_name=agent, run_id=run_id,
                          target=target, details=details)
            else:
                self.line(when, analyst, "agent_step", step, channel=Channel.AGENT, agent_name=agent, run_id=run_id,
                          details=details)


# ------------------------------------------------------------------------------------- invoice stories


def _citations_in(text: str) -> list[str]:
    """Pull 'file.pdf §RULE-1.2' citations out of a sentence; a bare '§AP-7.3' refers to the AP policy."""
    citations = re.findall(r"([\w-]+\.pdf) §([\w.-]+[\w])", text)
    found = [f"{document} §{rule}" for document, rule in citations]
    found += [f"ap-policy.pdf §{rule}" for rule in re.findall(r"[(,] ?§([\w.-]+[\w])", text)]
    return list(dict.fromkeys(found))


def _label(status: str) -> str:
    return status.replace("_", " ").upper()


def _record_request(session: Session, people: dict[str, User], story: dict) -> ChangeRequest:
    facts = InvoiceFacts.from_values(story["invoice"])
    supplier_name = story["invoice"]["supplier_name"]
    status = {"applied": ChangeRequestStatus.APPLIED, "rejected": ChangeRequestStatus.REJECTED,
              "pending": ChangeRequestStatus.PENDING}[story["decision"]]
    decided = status != ChangeRequestStatus.PENDING
    request = ChangeRequest(
        request_type=ChangeRequestType.RECORD_INVOICE, status=status,
        summary=f"Record {facts.invoice_number} ({supplier_name}, {format_inr(facts.total_amount)}) as "
                f"{_label(story['proposed'])}",
        target_reference=facts.invoice_number,
        proposed_values={"invoice": facts.to_values(), "routing_status": story["proposed"],
                         "file_name": story["file_name"],
                         "page_count": story["reading"]["pages"] if story["reading"] else 1,
                         "check_results": story["checks"]},
        previous_values={}, reason=story["reason"], policy_citations=story["citations"],
        requested_by_user_id=people[story["analyst"]].id, requested_via_channel=story.get("channel", Channel.AGENT),
        agent_name=story.get("agent_name", "supervisor"), run_id=story["run_id"], requested_at=story["sent_at"],
        decided_by_user_id=people[data.MANAGER].id if decided else None,
        decided_at=story["decided_at"] if decided else None, decision_note=story["decision_note"],
        result_summary="Rejected: nothing was changed." if status == ChangeRequestStatus.REJECTED else "")
    session.add(request)
    session.flush()
    return request


def _store_invoice(session: Session, story: dict, request: ChangeRequest) -> Invoice:
    facts = InvoiceFacts.from_values(story["invoice"])
    recorded_on = story["decided_at"]
    invoice = Invoice(
        supplier_id=facts.supplier_id, invoice_number=facts.invoice_number, invoice_date=facts.invoice_date,
        po_number=facts.po_number, currency=data.CURRENCY, supplier_gstin=facts.supplier_gstin,
        place_of_supply_state_code=facts.place_of_supply_state_code, subtotal=facts.subtotal,
        cgst_amount=facts.cgst_amount, sgst_amount=facts.sgst_amount, igst_amount=facts.igst_amount,
        total_amount=facts.total_amount, status=story["final_status"], status_reason=story["final_reason"],
        policy_citations=_citations_in(story["final_reason"]) or story["citations"],
        check_results={"checks": story["checks"]}, file_name=story["file_name"],
        page_count=story["reading"]["pages"] if story["reading"] else 1,
        recorded_via_channel=request.requested_via_channel, run_id=story["run_id"],
        recorded_from_request_id=request.id, created_at=recorded_on,
        updated_at=story["follow_ups"][-1]["decided_at"] if story["follow_ups"] else recorded_on,
    )
    invoice.lines = [InvoiceLine(line_number=line.line_number, item_code=line.item_code,
                                 description=line.description, quantity=line.quantity,
                                 unit_price=line.unit_price, line_total=line.line_total) for line in facts.lines]
    session.add(invoice)
    session.flush()
    if story["proposed"] == "ready_for_approval":
        request.result_summary = f"Recorded as invoice #{invoice.id} and APPROVED for payment by Ravi Shah."
    else:
        request.result_summary = f"Recorded as invoice #{invoice.id}, status {_label(story['proposed'])}."
    return invoice


def _follow_up(session: Session, people: dict[str, User], history: History, story: dict, invoice: Invoice,
               follow_up: dict) -> None:
    """What happened after an invoice went on hold: the goods arrived, or a credit note came, and the
    Analyst asked for it to be released."""
    manager = people[data.MANAGER]
    supplier_name = story["invoice"]["supplier_name"]
    if follow_up["kind"] == "goods_receipt":
        lines = ", ".join(f"{line['item_code']} × {line['quantity_received']}" for line in follow_up["lines"])
        request = ChangeRequest(
            request_type=ChangeRequestType.RECORD_GOODS_RECEIPT, status=ChangeRequestStatus.APPLIED,
            summary=f"Goods received on {follow_up['po_number']} ({supplier_name}): {lines}",
            target_reference=follow_up["po_number"],
            proposed_values={"goods_receipt": {"po_number": follow_up["po_number"],
                                               "received_date": follow_up["received_date"].isoformat(),
                                               "notes": "", "lines": follow_up["lines"]}},
            reason="Delivery checked in at the stores against the delivery challan.",
            policy_citations=["ap-policy.pdf §AP-3.2"], requested_by_user_id=people[follow_up["requested_by"]].id,
            requested_via_channel=Channel.MCP, agent_name="claude-code", requested_at=follow_up["requested_at"],
            decided_by_user_id=manager.id, decided_at=follow_up["decided_at"],
            result_summary=f"Goods receipt {follow_up['grn_number']} recorded for {follow_up['po_number']}.")
        session.add(request)
        session.flush()
        history.request_lines(request, follow_up["requested_by"], data.MANAGER)
        return
    request = ChangeRequest(
        request_type=ChangeRequestType.UPDATE_INVOICE_STATUS, status=ChangeRequestStatus.APPLIED,
        summary=f"{invoice.invoice_number} ({supplier_name}): {_label(story['status'])} → READY FOR APPROVAL",
        target_reference=invoice.invoice_number,
        proposed_values={"invoice_id": invoice.id, "new_status": "ready_for_approval"},
        previous_values={"status": story["status"]}, reason=follow_up["reason"],
        policy_citations=["ap-policy.pdf §AP-10"], requested_by_user_id=people[follow_up["requested_by"]].id,
        requested_via_channel=Channel.MCP, agent_name=follow_up["agent_name"], requested_at=follow_up["requested_at"],
        decided_by_user_id=manager.id, decided_at=follow_up["decided_at"],
        result_summary=f"Invoice {invoice.invoice_number} is now APPROVED for payment by Ravi Shah.")
    session.add(request)
    session.flush()
    history.request_lines(request, follow_up["requested_by"], data.MANAGER)
    history.line(follow_up["decided_at"], data.MANAGER, "invoice_approved", "approve invoice", channel=Channel.PAGE,
                 target=invoice.invoice_number,
                 details={"invoice_id": invoice.id, "total_amount": str(invoice.total_amount), "run_id": invoice.run_id})


def _earlier_waiting_stories() -> list[dict]:
    """The two invoices that were already waiting for the Manager before the busy months were added."""
    stories = []
    for pending in data.PENDING_INVOICE_REQUESTS:
        by_agent = pending["channel"] == Channel.AGENT
        problem = "no_goods_receipt" if pending["status"] == "on_hold" else None
        sent = at("2026-12-18", 16, 42) if by_agent else at("2026-12-18", 17, 5)
        stories.append({
            "invoice": pending["invoice"], "analyst": pending["requested_by"], "run_id": pending["run_id"],
            "reading": {"kind": "pdf", "pages": 1, "model": busy_months.TEXT_MODEL, "tokens": 2210,
                        "duration_ms": 1480, "how": "read 1 page from the PDF text"} if by_agent else None,
            "uploaded_at": sent - timedelta(minutes=6), "sent_at": sent, "decided_at": None, "decision": "pending",
            "decision_note": "", "follow_ups": [], "problem": problem, "status": pending["status"],
            "proposed": pending["status"], "reason": pending["reason"], "citations": pending["citations"],
            "channel": pending["channel"], "agent_name": pending["agent_name"],
            "checks": busy_months.checks_for(problem, pending["reason"])})
    return stories


def load_invoice_stories(session: Session, people: dict[str, User]) -> None:
    history = History(session, people)
    stories = [*data.INVOICE_HISTORY, *data.WAITING_INVOICE_STORIES, *data.REJECTED_INVOICE_STORIES,
               *_earlier_waiting_stories()]
    for story in sorted(stories, key=lambda story: story["sent_at"]):
        extension = "jpg" if (story["reading"] or {}).get("kind") == "jpeg" else "pdf"
        story.setdefault("file_name", f"{story['invoice']['invoice_number'].replace('/', '-')}.{extension}")
        history.agent_run(story)
        request = _record_request(session, people, story)
        invoice = _store_invoice(session, story, request) if story["decision"] == "applied" else None
        history.request_lines(request, story["analyst"], data.MANAGER)
        if invoice and story["proposed"] == "ready_for_approval":
            history.line(story["decided_at"], data.MANAGER, "invoice_approved", "approve invoice", channel=Channel.PAGE,
                         target=invoice.invoice_number,
                         details={"invoice_id": invoice.id, "total_amount": str(invoice.total_amount),
                                  "run_id": invoice.run_id})
        for follow_up in story["follow_ups"]:
            _follow_up(session, people, history, story, invoice, follow_up)
    session.flush()


# ------------------------------------------------------------------------------------- other requests


def _request(session: Session, history: History, request_type: str, summary: str, target: str, proposed: dict,
             requested_by: str, requested_at: datetime, *, previous: dict | None = None, reason: str = "",
             citations: list[str] | None = None, decided_at: datetime | None = None,
             status: str = ChangeRequestStatus.PENDING, result_summary: str = "") -> ChangeRequest:
    people = history.people
    request = ChangeRequest(
        request_type=request_type, status=status, summary=summary, target_reference=target,
        proposed_values=proposed, previous_values=previous or {}, reason=reason,
        policy_citations=citations or [], requested_by_user_id=people[requested_by].id,
        requested_via_channel=Channel.MCP, agent_name="claude-code", requested_at=requested_at,
        decided_by_user_id=people[data.MANAGER].id if decided_at else None, decided_at=decided_at,
        result_summary=result_summary,
    )
    session.add(request)
    session.flush()
    history.request_lines(request, requested_by, data.MANAGER)
    return request


def load_other_requests(session: Session, people: dict[str, User]) -> None:
    """Supplier blocks, cancelled orders, and the supplier and order still waiting for the Manager."""
    history, applied = History(session, people), ChangeRequestStatus.APPLIED
    for supplier_id, buyer, asked, decided, why in (
            ("SUP-007", data.PROCUREMENT, at("2026-11-05", 10, 5), at("2026-11-05", 12, 30),
             "GST portal shows the registration as cancelled."),
            ("SUP-014", data.SECOND_BUYER, at("2026-12-03", 9, 50), at("2026-12-03", 11, 15),
             "GST portal shows the GSTIN as suspended; returns not filed since September.")):
        entry = data.supplier(supplier_id)
        _request(session, history, ChangeRequestType.UPDATE_SUPPLIER_STATUS, f"Block {entry['name']}", supplier_id,
                 {"supplier_id": supplier_id, "new_status": "blocked", "status_reason": entry["status_reason"]},
                 buyer, asked, previous={"status": "active"}, reason=why, citations=["ap-policy.pdf §AP-7.8"],
                 decided_at=decided, status=applied, result_summary=f"{supplier_id} blocked")
    for po_number, note in data.CANCELLED_PURCHASE_ORDER_NOTES.items():
        order = session.get(PurchaseOrder, po_number)
        asked = at("2026-11-05", 10, 20) if po_number == "PO-0919" else at(order.order_date + timedelta(days=6), 11, 40)
        _request(session, history, ChangeRequestType.UPDATE_PURCHASE_ORDER_STATUS,
                 f"{po_number} ({order.supplier.name}): OPEN → CANCELLED", po_number,
                 {"po_number": po_number, "new_status": "cancelled"}, data.BUYER_OF.get(po_number, data.PROCUREMENT),
                 asked, previous={"status": "open"}, reason=note,
                 citations=["ap-policy.pdf §AP-7.8"] if po_number == "PO-0919" else [],
                 decided_at=asked + timedelta(hours=2, minutes=15), status=applied, result_summary=f"{po_number} cancelled")

    # ---- waiting for the Manager
    po_number, supplier_id, order_date, ordered = data.PENDING_PURCHASE_ORDER
    lines = data.purchase_order_lines(supplier_id, ordered)
    total = sum((line["quantity"] * line["unit_price"] for line in lines), Decimal("0"))
    _request(session, history, ChangeRequestType.CREATE_PURCHASE_ORDER,
             f"New {po_number} for Ironclad Industrial Parts Ltd, {format_inr(total)} before GST", po_number,
             {"purchase_order": {"po_number": po_number, "supplier_id": supplier_id, "order_date": order_date,
                                 "expected_delivery_date": "2026-12-28", "delivery_location": "Stores - Pune",
                                 "notes": "Monthly fastener replenishment.",
                                 "lines": [{"item_code": line["item_code"], "quantity": str(line["quantity"]),
                                            "unit_price": str(line["unit_price"])} for line in lines]}},
             data.PROCUREMENT, at("2026-12-17", 11, 0), reason="Monthly fastener replenishment at contract prices.",
             citations=["contract-ironclad.pdf §3.1"])
    new_supplier = dict(data.PENDING_NEW_SUPPLIER)
    _request(session, history, ChangeRequestType.CREATE_SUPPLIER, f"New supplier: {new_supplier['name']}",
             new_supplier["id"], {"supplier": new_supplier}, data.SECOND_BUYER, at("2026-12-16", 14, 20),
             reason="Second source for M8 fasteners; GST certificate, PAN and bank letter received.")
    session.flush()


def top_up_existing_data(session: Session) -> None:
    """Fill in what may be missing on a database loaded earlier: the items' contract prices and the
    people's demo password. Values already there are never overwritten."""
    for item in session.scalars(select(Item).where(Item.agreed_unit_price.is_(None))):
        if item.item_code in data.ITEMS:
            item.agreed_unit_price = data.ITEMS[item.item_code]["agreed_unit_price"]
    set_demo_passwords(session, only_missing=True)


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
        load_invoice_stories(session, people)
        load_other_requests(session, people)
    logger.info("demo data loaded")
    return True


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    load_everything()
