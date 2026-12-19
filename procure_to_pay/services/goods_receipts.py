"""goods_receipts.py - goods receipt notes (GRNs): what physically arrived for a purchase order.

  record_goods_receipt  only on an open order, only items on that order, never more in total than
                        was ordered (procurement-policy.pdf §PR-5.1, §PR-5.2)
"""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import (
    ChangeRequest,
    ChangeRequestType,
    GoodsReceipt,
    GoodsReceiptLine,
    PurchaseOrder,
    PurchaseOrderStatus,
)
from procure_to_pay.services.access_control import Actor, Permission, require
from procure_to_pay.services.errors import BusinessRuleError
from procure_to_pay.services.invoice_facts import to_date, to_decimal
from procure_to_pay.services.purchase_orders import (
    close_if_complete,
    existing_purchase_order,
    received_by_item,
)
from procure_to_pay.services.request_handling import (
    PreparedRequest,
    next_reference,
    paged_results,
    pending_requests,
    quantity_text,
)
from procure_to_pay.services.suppliers import user_name
from procure_to_pay.settings import today

POLICY = "procurement-policy.pdf"


def goods_receipt_details(session: Session, receipt: GoodsReceipt) -> dict:
    return {"grn_number": receipt.grn_number, "po_number": receipt.po_number,
            "supplier_name": receipt.purchase_order.supplier.name, "received_date": receipt.received_date,
            "received_at_location": receipt.received_at_location, "notes": receipt.notes,
            "recorded_by": user_name(session, receipt.recorded_by_user_id),
            "lines": [{"item_code": line.item_code, "quantity_received": quantity_text(line.quantity_received)}
                      for line in receipt.lines]}


def list_goods_receipts(session: Session, actor: Actor, po_number: str | None = None, limit: int | None = None,
                        offset: int | None = None) -> dict:
    require(actor, Permission.VIEW_RECORDS)
    query = select(GoodsReceipt)
    if po_number:
        query = query.where(GoodsReceipt.po_number == po_number.strip().upper())
    return paged_results(session, query.order_by(GoodsReceipt.received_date.desc(), GoodsReceipt.grn_number.desc()),
                         lambda receipt: goods_receipt_details(session, receipt), limit, offset)


def get_goods_receipts_for_purchase_order(session: Session, actor: Actor, po_number: str) -> dict:
    """Everything received on one PO, added up per item - what a three-way match compares against."""
    require(actor, Permission.VIEW_RECORDS)
    purchase_order = existing_purchase_order(session, po_number)
    return {"po_number": purchase_order.po_number,
            "goods_receipts": [goods_receipt_details(session, receipt) for receipt in purchase_order.goods_receipts],
            "received_by_item": {item: quantity_text(quantity)
                                 for item, quantity in received_by_item(purchase_order).items()}}


def waiting_quantities(session: Session, po_number: str) -> dict[str, Decimal]:
    """Quantities in goods-receipt requests still waiting for approval on this PO."""
    totals: dict[str, Decimal] = {}
    for request in pending_requests(session, ChangeRequestType.RECORD_GOODS_RECEIPT):
        if request.target_reference == po_number:
            for line in request.proposed_values["goods_receipt"]["lines"]:
                totals[line["item_code"]] = totals.get(line["item_code"], Decimal(0)) + Decimal(line["quantity_received"])
    return totals


def check_quantities(purchase_order: PurchaseOrder, lines: list[dict], also_waiting: dict[str, Decimal]) -> None:
    if purchase_order.status != PurchaseOrderStatus.OPEN:
        raise BusinessRuleError(f"{purchase_order.po_number} is {purchase_order.status}: it accepts no more goods "
                                f"receipts ({POLICY} §PR-6).")
    ordered = {line.item_code: line.quantity for line in purchase_order.lines}
    received = received_by_item(purchase_order)
    for line in lines:
        item_code, quantity = line["item_code"], Decimal(line["quantity_received"])
        if item_code not in ordered:
            raise BusinessRuleError(f"{item_code} is not on {purchase_order.po_number}.")
        total = received.get(item_code, Decimal(0)) + also_waiting.get(item_code, Decimal(0)) + quantity
        if total > ordered[item_code]:
            raise BusinessRuleError(f"{item_code}: {quantity_text(total)} would be received in total but only "
                                    f"{quantity_text(ordered[item_code])} were ordered. Return the extra goods "
                                    f"({POLICY} §PR-5.2).")


def prepare_record_goods_receipt(session: Session, actor: Actor, values: dict) -> PreparedRequest:
    proposed = dict(values.get("goods_receipt") or values)
    purchase_order = existing_purchase_order(session, proposed.get("po_number"))
    received_date = to_date(proposed.get("received_date") or today(), "received date")
    if received_date > today() or received_date < purchase_order.order_date:
        raise BusinessRuleError("The received date must be between the order date and today.")
    lines = []
    for position, line in enumerate(proposed.get("lines") or [], start=1):
        quantity = to_decimal(line.get("quantity_received", line.get("quantity")), f"line {position} quantity")
        if quantity <= 0:
            raise BusinessRuleError(f"Line {position}: the quantity received must be more than zero.")
        lines.append({"item_code": str(line.get("item_code") or "").strip().upper(), "quantity_received": str(quantity)})
    if not lines:
        raise BusinessRuleError("Say what was received: at least one item and quantity.")
    check_quantities(purchase_order, lines, waiting_quantities(session, purchase_order.po_number))
    received_text = ", ".join(f"{line['item_code']} × {quantity_text(Decimal(line['quantity_received']))}"
                              for line in lines)
    return PreparedRequest(f"Goods received on {purchase_order.po_number} ({purchase_order.supplier.name}): "
                           f"{received_text}", purchase_order.po_number,
                           {"goods_receipt": {"po_number": purchase_order.po_number,
                                              "received_date": received_date.isoformat(),
                                              "notes": str(proposed.get("notes") or ""), "lines": lines}},
                           policy_citations=[f"{POLICY} §PR-5.1", f"{POLICY} §PR-5.2"])


def apply_record_goods_receipt(session: Session, request: ChangeRequest, decider: Actor) -> str:
    proposed = request.proposed_values["goods_receipt"]
    purchase_order = existing_purchase_order(session, proposed["po_number"])
    check_quantities(purchase_order, proposed["lines"], {})
    grn_number = next_reference("GRN-", list(session.scalars(select(GoodsReceipt.grn_number))), 4)
    receipt = GoodsReceipt(grn_number=grn_number, po_number=purchase_order.po_number,
                           received_date=to_date(proposed["received_date"], "received date"),
                           received_at_location=purchase_order.delivery_location,
                           recorded_by_user_id=request.requested_by_user_id, notes=proposed.get("notes") or "")
    receipt.lines = [GoodsReceiptLine(item_code=line["item_code"], quantity_received=Decimal(line["quantity_received"]))
                     for line in proposed["lines"]]
    session.add(receipt)
    session.flush()
    session.refresh(purchase_order)
    closed = close_if_complete(session, purchase_order)
    return f"{grn_number} recorded on {purchase_order.po_number}" + (" (order now complete and closed)." if closed else ".")
