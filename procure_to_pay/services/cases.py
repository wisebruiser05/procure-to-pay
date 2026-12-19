"""cases.py - one CASE per invoice, for the agent page: the list, one case in full, and the dashboard.

A case is either
  invoice-<id>   a recorded invoice (approved, on hold, duplicate, exception), or
  request-<id>   an invoice still waiting for the Manager, or one the Manager rejected (never recorded).
Once a waiting invoice is approved, request-<id> leads to its invoice case, so links never break.

A case brings together what a reviewer needs on one page: the invoice and its lines, the purchase order
and goods receipts, the agent's checks with their policy citations, any request waiting for a decision,
and the HISTORY (case_history.py): the audit lines of every request and agent run behind this invoice.
Other requests (a new supplier, a cancelled order) are cases too: request-<id>, with their own history.
"""

import re
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import (
    AuditEvent,
    ChangeRequest,
    ChangeRequestStatus,
    ChangeRequestType,
    Invoice,
    PurchaseOrder,
    PurchaseOrderStatus,
    Supplier,
    SupplierStatus,
    User,
)
from procure_to_pay.services import case_history
from procure_to_pay.services.access_control import Actor, Permission, require
from procure_to_pay.services.change_requests import request_details
from procure_to_pay.services.errors import BusinessRuleError, NotFound
from procure_to_pay.services.goods_receipts import goods_receipt_details
from procure_to_pay.services.invoices import invoice_details
from procure_to_pay.services.purchase_orders import purchase_order_details
from procure_to_pay.services.request_handling import money_text, page
from procure_to_pay.services.suppliers import supplier_summary
from procure_to_pay.settings import today

CASE_STATUSES = ("waiting", "on_hold", "exception", "duplicate", "approved", "ready_for_approval", "rejected")
NEXT_STEP = {"waiting": "Manager to decide", "on_hold": "Waiting for the goods, a credit note or a corrected invoice",
             "exception": "Returned to the supplier for a corrected invoice", "duplicate": "Never to be paid",
             "rejected": "Returned to the Analyst", "approved": "", "ready_for_approval": "Manager to approve"}
SETTLED = ("approved", "duplicate")
MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
CASES_PER_PAGE = 25


# ------------------------------------------------------------------------------------- the list


def _invoice_row(invoice: Invoice, waiting: set[int]) -> dict:
    return {"case_key": f"invoice-{invoice.id}", "invoice_number": invoice.invoice_number,
            "supplier_id": invoice.supplier_id, "supplier_name": invoice.supplier.name,
            "po_number": invoice.po_number, "invoice_date": invoice.invoice_date,
            "total_amount": money_text(invoice.total_amount), "status": invoice.status,
            "next_step": "Status change waiting for the Manager" if invoice.id in waiting else NEXT_STEP[invoice.status],
            "last_activity": invoice.updated_at}


def _request_row(request: ChangeRequest, suppliers: dict[str, str]) -> dict:
    values = request.proposed_values.get("invoice", {})
    status = "waiting" if request.status == ChangeRequestStatus.PENDING else "rejected"
    return {"case_key": f"request-{request.id}", "invoice_number": values.get("invoice_number"),
            "supplier_id": values.get("supplier_id"), "supplier_name": suppliers.get(values.get("supplier_id"), ""),
            "po_number": values.get("po_number"), "invoice_date": date.fromisoformat(values["invoice_date"]),
            "total_amount": values.get("total_amount"), "status": status, "next_step": NEXT_STEP[status],
            "last_activity": request.decided_at or request.requested_at}


def all_case_rows(session: Session) -> list[dict]:
    suppliers = dict(session.execute(select(Supplier.id, Supplier.name)).all())
    waiting_changes = {request.proposed_values.get("invoice_id") for request in session.scalars(select(ChangeRequest).where(
        ChangeRequest.request_type == ChangeRequestType.UPDATE_INVOICE_STATUS,
        ChangeRequest.status == ChangeRequestStatus.PENDING))}
    rows = [_invoice_row(invoice, waiting_changes) for invoice in session.scalars(select(Invoice))]
    rows += [_request_row(request, suppliers) for request in session.scalars(select(ChangeRequest).where(
        ChangeRequest.request_type == ChangeRequestType.RECORD_INVOICE,
        ChangeRequest.status.in_([ChangeRequestStatus.PENDING, ChangeRequestStatus.REJECTED])))]
    return rows


def list_cases(session: Session, actor: Actor, text: str | None = None, status: str | None = None,
               supplier_id: str | None = None, month: str | None = None, limit: int | None = None,
               offset: int | None = None) -> dict:
    """Every invoice case, newest activity first. 'counts' gives the number per status for the same
    search, so the page can show how many are in each tab."""
    require(actor, Permission.VIEW_RECORDS)
    require(actor, Permission.VIEW_AUDIT_LOG)
    if month and not MONTH.match(month.strip()):
        raise BusinessRuleError("Give the month as YYYY-MM, for example 2026-11.")
    if status and status not in CASE_STATUSES:
        raise BusinessRuleError(f"The status must be one of: {', '.join(CASE_STATUSES)}.")
    rows = all_case_rows(session)
    if text and text.strip():
        needle = text.strip().lower()
        rows = [row for row in rows if any(needle in str(row[field] or "").lower()
                                           for field in ("invoice_number", "supplier_name", "po_number"))]
    if supplier_id:
        rows = [row for row in rows if row["supplier_id"] == supplier_id.strip().upper()]
    if month:
        rows = [row for row in rows if row["invoice_date"].isoformat().startswith(month.strip())]
    counts = Counter(row["status"] for row in rows)
    if status:
        rows = [row for row in rows if row["status"] == status]
    rows.sort(key=lambda row: row["last_activity"], reverse=True)
    limit, offset = page(limit or CASES_PER_PAGE, offset)
    return {"total": len(rows), "limit": limit, "offset": offset, "results": rows[offset:offset + limit],
            "counts": {name: counts.get(name, 0) for name in CASE_STATUSES if counts.get(name)}}


# ------------------------------------------------------------------------------------- one case


def _names(session: Session) -> dict[str, str]:
    return dict(session.execute(select(User.employee_code, User.full_name)).all())


def _history(session: Session, requests: list[ChangeRequest], invoice: Invoice | None) -> list[dict]:
    request_ids = [request.id for request in requests]
    run_ids = [run for run in {request.run_id for request in requests} | {invoice.run_id if invoice else None} if run]
    conditions = [AuditEvent.details["request_id"].as_integer().in_(request_ids)] if request_ids else []
    if run_ids:
        conditions.append(AuditEvent.run_id.in_(run_ids))
    if invoice:
        conditions.append((AuditEvent.event_type == "invoice_approved")
                          & (AuditEvent.details["invoice_id"].as_integer() == invoice.id))
    if not conditions:
        return []
    events = list(session.scalars(select(AuditEvent).where(or_(*conditions))))
    return case_history.tell(events, _names(session))


def _goods_receipt_requests(session: Session, invoice: Invoice, since: datetime) -> list[ChangeRequest]:
    """Goods arriving for this invoice's order while it was open belong to its story. Once it is settled
    (approved or a duplicate), later deliveries on the same order belong to other invoices."""
    if not invoice.po_number:
        return []
    query = select(ChangeRequest).where(
        ChangeRequest.request_type == ChangeRequestType.RECORD_GOODS_RECEIPT,
        ChangeRequest.target_reference == invoice.po_number, ChangeRequest.requested_at >= since)
    if invoice.status in SETTLED:
        query = query.where(ChangeRequest.requested_at <= invoice.updated_at)
    return list(session.scalars(query))


def _order_and_receipts(session: Session, po_number: str | None) -> tuple[dict | None, list[dict]]:
    order = session.get(PurchaseOrder, po_number) if po_number else None
    if order is None:
        return None, []
    return (purchase_order_details(session, order),
            [goods_receipt_details(session, receipt) for receipt in order.goods_receipts])


def _invoice_case(session: Session, invoice: Invoice) -> dict:
    recorded = session.get(ChangeRequest, invoice.recorded_from_request_id) if invoice.recorded_from_request_id else None
    status_changes = [request for request in session.scalars(select(ChangeRequest).where(
        ChangeRequest.request_type == ChangeRequestType.UPDATE_INVOICE_STATUS,
        ChangeRequest.target_reference == invoice.invoice_number).order_by(ChangeRequest.requested_at))
        if request.proposed_values.get("invoice_id") == invoice.id]
    started = recorded.requested_at - timedelta(hours=1) if recorded else invoice.created_at
    requests = [request for request in (recorded,) if request] + status_changes + \
        _goods_receipt_requests(session, invoice, started)
    pending = next((request for request in status_changes if request.status == ChangeRequestStatus.PENDING), None)
    order, receipts = _order_and_receipts(session, invoice.po_number)
    details = invoice_details(session, invoice)
    return {"case_key": f"invoice-{invoice.id}", "status": invoice.status, "next_step": NEXT_STEP[invoice.status],
            "invoice": details, "checks": details.pop("check_results"), "supplier": supplier_summary(invoice.supplier),
            "purchase_order": order, "goods_receipts": receipts,
            "requests": [request_details(session, request) for request in requests],
            "pending_request": request_details(session, pending) if pending else None,
            "decision_note": recorded.decision_note if recorded else "",
            "history": _history(session, requests, invoice)}


def _request_case(session: Session, request: ChangeRequest) -> dict:
    status = "waiting" if request.status == ChangeRequestStatus.PENDING else request.status
    proposed = request.proposed_values or {}
    invoice = proposed.get("invoice")
    supplier_id = (invoice or {}).get("supplier_id") or proposed.get("supplier_id") or \
        (proposed.get("purchase_order") or {}).get("supplier_id")
    supplier = session.get(Supplier, supplier_id) if supplier_id else None
    order, receipts = _order_and_receipts(session, (invoice or {}).get("po_number") or proposed.get("po_number"))
    details = request_details(session, request)
    return {"case_key": f"request-{request.id}", "status": status,
            "next_step": NEXT_STEP.get(status, ""), "request": details, "invoice": invoice,
            "checks": proposed.get("check_results") or [], "supplier": supplier_summary(supplier) if supplier else None,
            "purchase_order": order, "goods_receipts": receipts if invoice else [], "requests": [details],
            "pending_request": details if request.status == ChangeRequestStatus.PENDING else None,
            "decision_note": request.decision_note, "history": _history(session, [request], None)}


def get_case(session: Session, actor: Actor, case_key: str) -> dict:
    require(actor, Permission.VIEW_RECORDS)
    require(actor, Permission.VIEW_AUDIT_LOG)
    kind, _, number = (case_key or "").partition("-")
    if kind not in ("invoice", "request") or not number.isdigit():
        raise NotFound(f"There is no case '{case_key}'. Cases look like invoice-12 or request-7.")
    if kind == "invoice":
        invoice = session.get(Invoice, int(number))
        if invoice is None:
            raise NotFound(f"There is no case {case_key}.")
        return _invoice_case(session, invoice)
    request = session.get(ChangeRequest, int(number))
    if request is None:
        raise NotFound(f"There is no case {case_key}.")
    if request.request_type == ChangeRequestType.RECORD_INVOICE and request.status == ChangeRequestStatus.APPLIED:
        invoice = session.scalar(select(Invoice).where(Invoice.recorded_from_request_id == request.id))
        if invoice:
            return _invoice_case(session, invoice)
    return _request_case(session, request)


# ------------------------------------------------------------------------------------- the dashboard


def _tile(label: str, count: int, link: str, amount: Decimal | None = None, hint: str = "") -> dict:
    return {"label": label, "count": count, "amount": money_text(amount) if amount is not None else None,
            "link": link, "hint": hint}


def dashboard(session: Session, actor: Actor) -> dict:
    """Four figures for the person's role, the latest cases, and this month's invoice value by supplier."""
    require(actor, Permission.VIEW_RECORDS)
    require(actor, Permission.VIEW_AUDIT_LOG)
    rows = all_case_rows(session)
    by_status = Counter(row["status"] for row in rows)
    month_start = today().replace(day=1)
    pending = list(session.scalars(select(ChangeRequest).where(ChangeRequest.status == ChangeRequestStatus.PENDING)))
    approved_this_month = list(session.scalars(select(Invoice).where(
        Invoice.status == "approved", func.date(Invoice.updated_at) >= month_start)))
    approved_value = sum((invoice.total_amount for invoice in approved_this_month), Decimal("0"))

    if actor.role == "Manager":
        tiles = [_tile("Waiting for me", len(pending), "/approvals", hint="requests to approve or reject"),
                 _tile("On hold", by_status["on_hold"], "/cases?status=on_hold"),
                 _tile("Approved this month", len(approved_this_month), "/cases?status=approved", approved_value),
                 _tile("Exceptions", by_status["exception"], "/cases?status=exception")]
    elif actor.role == "Analyst":
        mine = [request for request in pending if request.requested_by_user_id == actor.user_id]
        returned = session.scalar(select(func.count()).select_from(ChangeRequest).where(
            ChangeRequest.requested_by_user_id == actor.user_id, ChangeRequest.status == ChangeRequestStatus.REJECTED,
            ChangeRequest.decided_at >= datetime.combine(today() - timedelta(days=60), datetime.min.time())))
        tiles = [_tile("Sent, waiting", len(mine), "/cases?status=waiting", hint="sent by you"),
                 _tile("On hold", by_status["on_hold"], "/cases?status=on_hold"),
                 _tile("Returned to me", returned, "/cases?status=rejected", hint="last 60 days"),
                 _tile("Approved this month", len(approved_this_month), "/cases?status=approved", approved_value)]
    else:
        open_orders = list(session.scalars(select(PurchaseOrder).where(PurchaseOrder.status == PurchaseOrderStatus.OPEN)))
        awaiting = [order for order in open_orders if not order.goods_receipts]
        mine = [request for request in pending if request.requested_by_user_id == actor.user_id]
        blocked = session.scalar(select(func.count()).select_from(Supplier).where(Supplier.status == SupplierStatus.BLOCKED))
        tiles = [_tile("Open orders", len(open_orders), "/purchasing?tab=orders&status=open"),
                 _tile("Awaiting delivery", len(awaiting), "/purchasing?tab=orders&status=open", hint="no goods receipt yet"),
                 _tile("My requests waiting", len(mine), "/approvals"),
                 _tile("Blocked suppliers", blocked, "/purchasing?status=blocked")]

    this_month = Counter()
    for invoice in session.scalars(select(Invoice).where(Invoice.invoice_date >= month_start)):
        this_month[invoice.supplier.name] += invoice.total_amount
    rows.sort(key=lambda row: row["last_activity"], reverse=True)
    return {"role": actor.role, "today": today(), "tiles": tiles, "recent_cases": rows[:8],
            "value_by_supplier": [{"supplier_name": name, "total_amount": money_text(amount)}
                                  for name, amount in this_month.most_common(6)]}
