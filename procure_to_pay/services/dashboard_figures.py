"""dashboard_figures.py - the numbers on the KPI tiles and charts: counts and rupee totals.

Each page of the screens opens with a strip of tiles ("On hold: 3, ₹4,12,880"). Clicking a tile
filters the page. The figures are computed here, from the same records the lists show.
"""

from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import (
    AuditEvent,
    ChangeRequest,
    ChangeRequestStatus,
    ChangeRequestType,
    GoodsReceipt,
    Invoice,
    InvoiceStatus,
    PurchaseOrder,
    PurchaseOrderStatus,
    Supplier,
    UNPAID_STATUSES,
    User,
)
from procure_to_pay.services.access_control import DECIDERS, Actor, Permission, require
from procure_to_pay.services.purchase_orders import invoiced_by_item, received_by_item
from procure_to_pay.settings import start_of_today, today

def _count_and_total(session: Session, *conditions) -> tuple[int, Decimal]:
    count, total = session.execute(select(func.count(Invoice.id), func.coalesce(func.sum(Invoice.total_amount), 0))
                                   .where(*conditions)).one()
    return count, Decimal(total)


def invoice_figures(session: Session, actor: Actor) -> dict[str, tuple[int, Decimal]]:
    require(actor, Permission.VIEW_RECORDS)
    week_end = today() + timedelta(days=7)
    figures = {status.value: _count_and_total(session, Invoice.status == status) for status in InvoiceStatus}
    figures["due_this_week"] = _count_and_total(session, Invoice.status.in_(UNPAID_STATUSES), Invoice.due_date >= today(),
                                                Invoice.due_date <= week_end)
    figures["overdue"] = _count_and_total(session, Invoice.status.in_(UNPAID_STATUSES), Invoice.due_date < today())
    figures["all"] = _count_and_total(session)
    return figures


def oldest_overdue(session: Session) -> Invoice | None:
    return session.scalar(select(Invoice).where(Invoice.status.in_(UNPAID_STATUSES), Invoice.due_date < today())
                          .order_by(Invoice.due_date).limit(1))


def why_on_hold(session: Session, actor: Actor) -> list[tuple[str, int]]:
    """The rule each on-hold or exception invoice is waiting on, most common first."""
    require(actor, Permission.VIEW_RECORDS)
    reasons = Counter()
    for citations in session.scalars(select(Invoice.policy_citations).where(
            Invoice.status.in_([InvoiceStatus.ON_HOLD, InvoiceStatus.EXCEPTION]))):
        reasons[(citations or ["(no rule cited)"])[-1]] += 1
    return reasons.most_common(6)


def request_figures(session: Session, actor: Actor) -> dict[str, int]:
    require(actor, Permission.VIEW_RECORDS)
    my_types = [kind for kind, roles in DECIDERS.items() if actor.role in roles]
    pending = ChangeRequest.status == ChangeRequestStatus.PENDING
    week_ago = datetime.now(timezone.utc) - timedelta(days=7)

    def count(*conditions) -> int:
        return session.scalar(select(func.count(ChangeRequest.id)).where(*conditions))

    return {"waiting_for_me": count(pending, ChangeRequest.request_type.in_(my_types),
                                    ChangeRequest.requested_by_user_id != actor.user_id),
            "all_pending": count(pending),
            "requested_by_me": count(ChangeRequest.requested_by_user_id == actor.user_id),
            "my_pending": count(pending, ChangeRequest.requested_by_user_id == actor.user_id),
            "decided_this_week": count(ChangeRequest.status != ChangeRequestStatus.PENDING,
                                       ChangeRequest.decided_at >= week_ago)}


def invoices_waiting_for_payment_approval(session: Session, actor: Actor) -> list[Invoice]:
    """READY FOR APPROVAL invoices this Manager may still approve (not their own second approval), soonest due first."""
    if not actor.role == "Manager":
        return []
    return [invoice for invoice in session.scalars(select(Invoice).where(
                Invoice.status == InvoiceStatus.READY_FOR_APPROVAL).order_by(Invoice.due_date))
            if all(approval.approver_user_id != actor.user_id for approval in invoice.approvals)]


def purchase_order_stage(purchase_order: PurchaseOrder) -> str:
    """open_awaiting (nothing received yet), partially_received, closed or cancelled."""
    if purchase_order.status != PurchaseOrderStatus.OPEN:
        return purchase_order.status
    received = received_by_item(purchase_order)
    return "partially_received" if received else "open_awaiting"


def pending_requests(session: Session, request_type: str) -> int:
    return session.scalar(select(func.count(ChangeRequest.id)).where(
        ChangeRequest.status == ChangeRequestStatus.PENDING, ChangeRequest.request_type == request_type))


def purchase_order_figures(session: Session, actor: Actor) -> dict[str, int]:
    require(actor, Permission.VIEW_RECORDS)
    stages = Counter(purchase_order_stage(order) for order in session.scalars(select(PurchaseOrder)))
    pending = pending_requests(session, ChangeRequestType.CREATE_PURCHASE_ORDER)
    return {"pending_approval": pending, "open_awaiting": stages["open_awaiting"],
            "partially_received": stages["partially_received"],
            "closed_or_cancelled": stages[PurchaseOrderStatus.CLOSED] + stages[PurchaseOrderStatus.CANCELLED],
            "all": sum(stages.values())}


def goods_receipt_groups(session: Session) -> dict[str, list[str]]:
    """GRN numbers by tile: received this week, on a PO not yet fully delivered, not yet fully invoiced."""
    week_start = today() - timedelta(days=6)
    groups = {"this_week": [], "partial_deliveries": [], "not_yet_invoiced": [], "all": []}
    for receipt in session.scalars(select(GoodsReceipt).order_by(GoodsReceipt.received_date.desc())):
        order = receipt.purchase_order
        received, invoiced = received_by_item(order), invoiced_by_item(session, order.po_number)
        groups["all"].append(receipt.grn_number)
        if receipt.received_date >= week_start:
            groups["this_week"].append(receipt.grn_number)
        if any(received.get(line.item_code, 0) < line.quantity for line in order.lines):
            groups["partial_deliveries"].append(receipt.grn_number)
        if any(invoiced.get(item, 0) < quantity for item, quantity in received.items()):
            groups["not_yet_invoiced"].append(receipt.grn_number)
    return groups


def supplier_figures(session: Session, actor: Actor) -> dict[str, int]:
    from procure_to_pay.services.suppliers import bank_changed_recently

    require(actor, Permission.VIEW_RECORDS)
    suppliers = list(session.scalars(select(Supplier)))
    pending = pending_requests(session, ChangeRequestType.CREATE_SUPPLIER)
    return {"active": sum(supplier.status == "active" for supplier in suppliers), "pending_approval": pending,
            "blocked": sum(supplier.status == "blocked" for supplier in suppliers),
            "bank_changed": sum(bank_changed_recently(supplier) for supplier in suppliers), "all": len(suppliers)}


def audit_figures(session: Session, actor: Actor) -> dict[str, int]:
    require(actor, Permission.VIEW_AUDIT_LOG)
    midnight = start_of_today()

    def count(*conditions) -> int:
        return session.scalar(select(func.count(AuditEvent.id)).where(*conditions))

    return {"today": count(AuditEvent.occurred_at >= midnight),
            "approvals": count(AuditEvent.event_type.in_(["request_decided", "invoice_approved", "invoice_rejected"])),
            "refusals": count(AuditEvent.outcome == "refused"),
            "mcp_calls": count(AuditEvent.channel == "mcp"), "agent_calls": count(AuditEvent.channel == "agent"),
            "all": count()}


def user_figures(session: Session, actor: Actor) -> dict[str, int]:
    require(actor, Permission.MANAGE_USERS_AND_KEYS)
    return {"active_users": session.scalar(select(func.count(User.id)).where(User.is_active)),
            "all_users": session.scalar(select(func.count(User.id)))}
