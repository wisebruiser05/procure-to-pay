"""purchase_orders.py - purchase orders: looking them up, and asking to create one or change its status.

  create_purchase_order         only for an active supplier (ap-policy.pdf §AP-7.8), only at the
                                prices agreed in the supplier's contract (contract §3.1)
  update_purchase_order_status  open -> cancelled (only while nothing was received), or
                                open -> closed (part delivered; the rest will not come)

A purchase order also closes by itself once everything ordered has been received and invoiced.
"""

from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import (
    ChangeRequest,
    ChangeRequestType,
    Invoice,
    InvoiceLine,
    InvoiceStatus,
    Item,
    PurchaseOrder,
    PurchaseOrderLine,
    PurchaseOrderStatus,
    Supplier,
    SupplierStatus,
)
from procure_to_pay.formatting import format_inr
from procure_to_pay.services.access_control import Actor, Permission, require
from procure_to_pay.services.errors import BusinessRuleError, NotFound
from procure_to_pay.services.invoice_facts import to_date, to_decimal
from procure_to_pay.services.request_handling import (
    PreparedRequest,
    money_text,
    next_reference,
    paged_results,
    pending_requests,
    quantity_text,
)
from procure_to_pay.services.suppliers import existing_supplier, user_name
from procure_to_pay.settings import today

BLOCKED_RULE = "ap-policy.pdf §AP-7.8"
INVOICE_STATUSES_THAT_COUNT = [status for status in InvoiceStatus if status != InvoiceStatus.DUPLICATE]


# ------------------------------------------------------------------------------------- quantities

def received_by_item(purchase_order: PurchaseOrder) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for receipt in purchase_order.goods_receipts:
        for line in receipt.lines:
            totals[line.item_code] = totals.get(line.item_code, Decimal(0)) + line.quantity_received
    return totals


def invoiced_by_item(session: Session, po_number: str) -> dict[str, Decimal]:
    rows = session.execute(
        select(InvoiceLine.item_code, func.sum(InvoiceLine.quantity)).join(Invoice)
        .where(Invoice.po_number == po_number, Invoice.status.in_(INVOICE_STATUSES_THAT_COUNT))
        .group_by(InvoiceLine.item_code))
    return {item_code: quantity for item_code, quantity in rows}


def close_if_complete(session: Session, purchase_order: PurchaseOrder | None) -> bool:
    """Close an open PO once every line has been fully received and fully invoiced."""
    if purchase_order is None or purchase_order.status != PurchaseOrderStatus.OPEN:
        return False
    received, invoiced = received_by_item(purchase_order), invoiced_by_item(session, purchase_order.po_number)
    if all(received.get(line.item_code, 0) >= line.quantity and invoiced.get(line.item_code, 0) >= line.quantity
           for line in purchase_order.lines):
        purchase_order.status = PurchaseOrderStatus.CLOSED
        purchase_order.notes = (purchase_order.notes + " " if purchase_order.notes else "") + \
            "Closed automatically: everything ordered was received and invoiced."
        return True
    return False


# ------------------------------------------------------------------------------------- look-ups

def purchase_order_summary(purchase_order: PurchaseOrder) -> dict:
    return {"po_number": purchase_order.po_number, "supplier_id": purchase_order.supplier_id,
            "supplier_name": purchase_order.supplier.name, "order_date": purchase_order.order_date,
            "status": purchase_order.status, "total_before_tax": money_text(purchase_order.total_before_tax),
            "goods_receipts": len(purchase_order.goods_receipts)}


def purchase_order_details(session: Session, purchase_order: PurchaseOrder) -> dict:
    received, invoiced = received_by_item(purchase_order), invoiced_by_item(session, purchase_order.po_number)
    return {
        **purchase_order_summary(purchase_order),
        "expected_delivery_date": purchase_order.expected_delivery_date,
        "delivery_location": purchase_order.delivery_location, "currency": purchase_order.currency,
        "notes": purchase_order.notes, "created_by": user_name(session, purchase_order.created_by_user_id),
        "approved_by": user_name(session, purchase_order.approved_by_user_id),
        "lines": [{"line_number": line.line_number, "item_code": line.item_code, "description": line.description,
                   "quantity": quantity_text(line.quantity), "unit_price": money_text(line.unit_price),
                   "gst_rate_percent": str(line.gst_rate_percent), "line_total": money_text(line.line_total),
                   "received": quantity_text(received.get(line.item_code, Decimal(0))),
                   "invoiced": quantity_text(invoiced.get(line.item_code, Decimal(0)))}
                  for line in purchase_order.lines],
        "goods_receipt_numbers": [receipt.grn_number for receipt in purchase_order.goods_receipts],
    }


def search_purchase_orders(session: Session, actor: Actor, text: str | None = None, supplier_id: str | None = None,
                           status: str | None = None, limit: int | None = None, offset: int | None = None) -> dict:
    require(actor, Permission.VIEW_RECORDS)
    query = select(PurchaseOrder).join(Supplier)
    if text and text.strip():
        pattern = f"%{text.strip()}%"
        query = query.where(or_(PurchaseOrder.po_number.ilike(pattern), Supplier.name.ilike(pattern)))
    if supplier_id:
        query = query.where(PurchaseOrder.supplier_id == supplier_id.strip().upper())
    if status:
        query = query.where(PurchaseOrder.status == status)
    return paged_results(session, query.order_by(PurchaseOrder.po_number.desc()), purchase_order_summary, limit, offset)


def existing_purchase_order(session: Session, po_number) -> PurchaseOrder:
    purchase_order = session.get(PurchaseOrder, str(po_number or "").strip().upper())
    if purchase_order is None:
        raise NotFound(f"There is no purchase order '{po_number}'.")
    return purchase_order


def get_purchase_order(session: Session, actor: Actor, po_number: str) -> dict:
    require(actor, Permission.VIEW_RECORDS)
    return purchase_order_details(session, existing_purchase_order(session, po_number))


# ------------------------------------------------------------------------------------- create

def prepare_create_purchase_order(session: Session, actor: Actor, values: dict) -> PreparedRequest:
    proposed = dict(values.get("purchase_order") or values)
    supplier = existing_supplier(session, proposed.get("supplier_id"))
    if supplier.status != SupplierStatus.ACTIVE:
        raise BusinessRuleError(f"{supplier.name} is {supplier.status}: no new orders may be placed ({BLOCKED_RULE}).")
    order_date = to_date(proposed.get("order_date") or today(), "order date")
    expected = to_date(proposed["expected_delivery_date"], "expected delivery date") \
        if proposed.get("expected_delivery_date") else None
    if expected and expected < order_date:
        raise BusinessRuleError("The expected delivery date cannot be before the order date.")
    lines, seen = [], set()
    for position, line in enumerate(proposed.get("lines") or [], start=1):
        item = session.get(Item, str(line.get("item_code") or "").strip().upper())
        if item is None or item.supplier_id != supplier.id:
            raise BusinessRuleError(f"Line {position}: item '{line.get('item_code')}' is not in {supplier.name}'s "
                                    f"contract ({supplier.contract_document} §3.1).")
        if item.item_code in seen:
            raise BusinessRuleError(f"Item {item.item_code} appears twice; put the whole quantity on one line.")
        seen.add(item.item_code)
        quantity = to_decimal(line.get("quantity"), f"line {position} quantity")
        if quantity <= 0:
            raise BusinessRuleError(f"Line {position}: the quantity must be more than zero.")
        price = to_decimal(line.get("unit_price") or item.agreed_unit_price, f"line {position} unit price")
        if item.agreed_unit_price is not None and price != item.agreed_unit_price:
            raise BusinessRuleError(f"Line {position} ({item.item_code}): {price} is not the contract price "
                                    f"{item.agreed_unit_price}. A different price needs a contract amendment first "
                                    f"({supplier.contract_document} §3.1).")
        lines.append({"item_code": item.item_code, "quantity": str(quantity), "unit_price": str(price)})
    if not lines:
        raise BusinessRuleError("A purchase order needs at least one line.")
    taken = list(session.scalars(select(PurchaseOrder.po_number)))
    taken += [request.target_reference
              for request in pending_requests(session, ChangeRequestType.CREATE_PURCHASE_ORDER)]
    po_number = next_reference("PO-", taken, 4)
    total = sum((Decimal(line["quantity"]) * Decimal(line["unit_price"]) for line in lines), Decimal("0"))
    purchase_order = {"po_number": po_number, "supplier_id": supplier.id, "order_date": order_date.isoformat(),
                      "expected_delivery_date": expected.isoformat() if expected else None,
                      "delivery_location": str(proposed.get("delivery_location") or "Stores - Pune"),
                      "notes": str(proposed.get("notes") or ""), "lines": lines}
    return PreparedRequest(f"New {po_number} for {supplier.name}, {format_inr(total)} before GST", po_number,
                           {"purchase_order": purchase_order},
                           policy_citations=[f"{supplier.contract_document} §3.1"] if supplier.contract_document else [])


def apply_create_purchase_order(session: Session, request: ChangeRequest, decider: Actor) -> str:
    proposed = request.proposed_values["purchase_order"]
    supplier = existing_supplier(session, proposed["supplier_id"])
    if supplier.status != SupplierStatus.ACTIVE:
        raise BusinessRuleError(f"{supplier.name} was {supplier.status} while this request waited: the order cannot "
                                f"be placed ({BLOCKED_RULE}). Reject the request instead.")
    po_number = proposed["po_number"]
    if session.get(PurchaseOrder, po_number):
        po_number = next_reference("PO-", list(session.scalars(select(PurchaseOrder.po_number))), 4)
    purchase_order = PurchaseOrder(
        po_number=po_number, supplier_id=supplier.id, order_date=to_date(proposed["order_date"], "order date"),
        expected_delivery_date=to_date(proposed["expected_delivery_date"], "expected delivery date")
        if proposed.get("expected_delivery_date") else None,
        delivery_location=proposed.get("delivery_location") or "Stores - Pune", status=PurchaseOrderStatus.OPEN,
        created_by_user_id=request.requested_by_user_id, approved_by_user_id=decider.user_id,
        notes=proposed.get("notes") or "")
    for number, line in enumerate(proposed["lines"], start=1):
        item = session.get(Item, line["item_code"])
        purchase_order.lines.append(PurchaseOrderLine(
            line_number=number, item_code=item.item_code, description=item.description,
            quantity=Decimal(line["quantity"]), unit_price=Decimal(line["unit_price"]),
            gst_rate_percent=item.gst_rate_percent))
    session.add(purchase_order)
    session.flush()
    return f"{po_number} placed with {supplier.name}."


# ------------------------------------------------------------------------------------- update_purchase_order_status

def check_status_change(purchase_order: PurchaseOrder, new_status: str) -> None:
    if new_status not in (PurchaseOrderStatus.CLOSED, PurchaseOrderStatus.CANCELLED):
        raise BusinessRuleError("An open purchase order can be changed to 'closed' or 'cancelled'.")
    if purchase_order.status != PurchaseOrderStatus.OPEN:
        raise BusinessRuleError(f"{purchase_order.po_number} is already {purchase_order.status}.")
    if new_status == PurchaseOrderStatus.CANCELLED and purchase_order.goods_receipts:
        raise BusinessRuleError(f"Goods have already been received on {purchase_order.po_number}, so it cannot be "
                                "cancelled; ask to close it instead.")
    if new_status == PurchaseOrderStatus.CLOSED and not purchase_order.goods_receipts:
        raise BusinessRuleError(f"Nothing has been received on {purchase_order.po_number}: cancel it instead of "
                                "closing it.")


def prepare_update_purchase_order_status(session: Session, actor: Actor, values: dict) -> PreparedRequest:
    purchase_order = existing_purchase_order(session, values.get("po_number"))
    new_status = str(values.get("new_status") or "").strip().lower()
    check_status_change(purchase_order, new_status)
    return PreparedRequest(f"{purchase_order.po_number} ({purchase_order.supplier.name}): "
                           f"{purchase_order.status.upper()} → {new_status.upper()}", purchase_order.po_number,
                           {"po_number": purchase_order.po_number, "new_status": new_status},
                           {"status": purchase_order.status})


def apply_update_purchase_order_status(session: Session, request: ChangeRequest, decider: Actor) -> str:
    purchase_order = existing_purchase_order(session, request.proposed_values["po_number"])
    new_status = request.proposed_values["new_status"]
    check_status_change(purchase_order, new_status)
    purchase_order.status = new_status
    purchase_order.notes = f"{new_status.capitalize()}: {request.reason}"
    return f"{purchase_order.po_number} is now {new_status}."
