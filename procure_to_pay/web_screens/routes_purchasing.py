"""routes_purchasing.py - purchase orders and goods receipts, and Procurement's requests to place,
cancel or close an order and to record what was delivered.
"""

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import PurchaseOrder, PurchaseOrderStatus, Supplier, SupplierStatus
from procure_to_pay.rest_api.api_authentication import database_work
from procure_to_pay.services import change_requests, dashboard_figures, goods_receipts, invoices, purchase_orders, suppliers
from procure_to_pay.services.access_control import Actor, Permission, can
from procure_to_pay.settings import today
from procure_to_pay.web_screens.page_rendering import (
    Column,
    ListPage,
    Tile,
    all_pages,
    chosen_tile,
    csv_download,
    flash,
    go_to,
    money,
    page_numbers,
    pending_request_columns,
    quantity,
    render,
    send_request,
    show_list,
    sliced,
    wants_csv,
)
from procure_to_pay.web_screens.signed_in_person import signed_in_person, submitted_form

router = APIRouter(include_in_schema=False)
ORDER_COLUMNS = [
    Column("PO", "po_number", link="/purchase-orders/{po_number}", sub="supplier_name"),
    Column("Order date", "order_date", "date"),
    Column("Expected", "expected_delivery_date", "date"),
    Column("Before GST", "total_before_tax", "money"),
    Column("Deliveries", "goods_receipts"),
    Column("Stage", "stage", "status"),
]
RECEIPT_COLUMNS = [
    Column("GRN", "grn_number"),
    Column("PO", "po_number", link="/purchase-orders/{po_number}", sub="supplier_name"),
    Column("Received", "received_date", "date"),
    Column("Items", "items_text"),
    Column("Recorded by", "recorded_by", sub="notes"),
]


# ------------------------------------------------------------------------------------- purchase orders

@router.get("/purchase-orders")
def order_register(request: Request, actor: Actor = Depends(signed_in_person),
                   session: Session = Depends(database_work)):
    figures = dashboard_figures.purchase_order_figures(session, actor)
    tiles = [Tile("pending_approval", "Waiting for approval", figures["pending_approval"], "new orders", "amber"),
             Tile("open_awaiting", "Open, awaiting delivery", figures["open_awaiting"], "nothing received yet", "blue"),
             Tile("partially_received", "Partly delivered", figures["partially_received"], "rest still to come"),
             Tile("closed_or_cancelled", "Closed or cancelled", figures["closed_or_cancelled"], "", "grey"),
             Tile("all", "All orders", figures["all"], "", "grey")]
    chosen = chosen_tile(request, tiles, "open_awaiting")
    limit, offset = page_numbers(request)
    if chosen == "pending_approval":
        found = change_requests.list_requests(session, actor, status="pending", request_type="create_purchase_order",
                                              limit=limit, offset=offset)
        columns, rows = pending_request_columns("Proposed order"), found["results"]
    else:
        text = request.query_params.get("text") or None
        supplier_id = request.query_params.get("supplier_id") or None
        rows = []
        for row in all_pages(lambda **page: purchase_orders.search_purchase_orders(session, actor, text, supplier_id,
                                                                                    **page)):
            order = session.get(PurchaseOrder, row["po_number"])
            stage = dashboard_figures.purchase_order_stage(order)
            wanted = {"all": True, "closed_or_cancelled": stage in ("closed", "cancelled")}.get(chosen, stage == chosen)
            if wanted:
                rows.append({**row, "stage": stage, "expected_delivery_date": order.expected_delivery_date})
        columns, found = ORDER_COLUMNS, sliced(rows, offset, limit)
    if wants_csv(request):
        return csv_download("purchase-orders", columns, rows)
    supplier_options = [(supplier.id, supplier.name) for supplier in session.scalars(select(Supplier).order_by(Supplier.name))]
    listing = ListPage("Purchase orders", "What we ordered, at the contract's agreed prices, and how much has arrived",
                       columns, found["results"], found["total"], limit, offset, tiles, chosen,
                       "Search PO number or supplier…",
                       filters=[{"name": "supplier_id", "label": "Supplier", "options": supplier_options}]
                       if chosen != "pending_approval" else [],
                       actions=[("/purchase-orders/new", "+ New purchase order")] if can(actor, Permission.REQUEST_PURCHASING_CHANGES) else [])
    return show_list(request, actor, listing)


def order_form(request: Request, actor: Actor, session: Session, supplier_id: str | None, values: dict,
               problem: str | None, status_code: int = 200):
    active = session.scalars(select(Supplier).where(Supplier.status == SupplierStatus.ACTIVE).order_by(Supplier.name))
    context = {"page_title": "New purchase order",
               "page_subtitle": "Only active suppliers, only at the prices agreed in their contract.",
               "chooser": {"label": "Supplier", "name": "supplier_id", "value": supplier_id,
                           "options": [(supplier.id, f"{supplier.name} ({supplier.id})") for supplier in active]},
               "values": values, "problem": problem, "hidden": {}, "fields": [], "lines": None,
               "cancel_address": "/purchase-orders",
               "citations": ["procurement-policy.pdf §PR-3.1", "procurement-policy.pdf §PR-3.2"]}
    if supplier_id:
        supplier = suppliers.get_supplier(session, actor, supplier_id)
        quantities = values.get("quantity") or []
        context["hidden"] = {"supplier_id": supplier["supplier_id"]}
        context["fields"] = [
            {"name": "order_date", "label": "Order date", "type": "date", "value": today().isoformat()},
            {"name": "expected_delivery_date", "label": "Expected delivery", "type": "date"},
            {"name": "delivery_location", "label": "Deliver to", "value": "Stores - Pune"},
            {"name": "notes", "label": "Notes for the supplier"},
            {"name": "reason", "label": "Why we need this order", "type": "textarea", "wide": True, "required": True},
        ]
        context["lines"] = {
            "title": f"Items from {supplier['name']}'s contract (enter a quantity for each item to order)",
            "headings": ["Item", "Description", "Unit", "GST", "Agreed price", "Quantity"],
            "help": f"Prices come from {supplier['contract_document']} §3.1 and cannot be changed here.",
            "rows": [{"cells": [item["item_code"], item["description"], item["unit"], f"{item['gst_rate_percent']}%",
                                money(item["agreed_unit_price"])],
                      "inputs": [{"name": "quantity", "label": f"Quantity of {item['item_code']}",
                                  "value": quantities[position] if position < len(quantities) else ""}],
                      "hidden": {"item_code": item["item_code"]}}
                     for position, item in enumerate(supplier["items"])]}
    return render(request, actor, "request_form.html", status_code=status_code, **context)


def as_list(value) -> list:
    return value if isinstance(value, list) else [value]


def chosen_lines(form: dict, quantity_name: str) -> list[dict]:
    return [{"item_code": code, quantity_name: amount}
            for code, amount in zip(as_list(form.get("item_code")), as_list(form.get("quantity")))
            if str(amount or "").strip() not in ("", "0")]


@router.get("/purchase-orders/new")
def new_order_form(request: Request, actor: Actor = Depends(signed_in_person), session: Session = Depends(database_work)):
    return order_form(request, actor, session, request.query_params.get("supplier_id"), {}, None)


@router.post("/purchase-orders/new")
async def ask_new_order(request: Request, actor: Actor = Depends(signed_in_person),
                        session: Session = Depends(database_work)):
    form = await submitted_form(request)
    values = {key: form.get(key) or None for key in ("supplier_id", "order_date", "expected_delivery_date",
                                                     "delivery_location", "notes")}
    values["lines"] = chosen_lines(form, "quantity")
    made, problem = send_request(request, actor, session, "create_purchase_order", values, str(form.get("reason") or ""))
    if problem:
        return order_form(request, actor, session, form.get("supplier_id"), form, problem, 422)
    return go_to(f"/approvals/{made.id}")


@router.get("/purchase-orders/{po_number}")
def order_detail(po_number: str, request: Request, actor: Actor = Depends(signed_in_person),
                 session: Session = Depends(database_work)):
    order = purchase_orders.get_purchase_order(session, actor, po_number)
    record = session.get(PurchaseOrder, order["po_number"])
    receipts = goods_receipts.get_goods_receipts_for_purchase_order(session, actor, order["po_number"])
    pending = [item for item in change_requests.list_requests(session, actor, status="pending", limit=50)["results"]
               if item["target_reference"] == order["po_number"]]
    return render(request, actor, "purchase_order_detail.html", page_title=f"Purchase order {order['po_number']}",
                  page_subtitle=f"{order['supplier_name']} · {money(order['total_before_tax'])} before GST",
                  order=order, stage=dashboard_figures.purchase_order_stage(record),
                  receipts=receipts["goods_receipts"], pending=pending, may_request=can(actor, Permission.REQUEST_PURCHASING_CHANGES),
                  invoices=invoices.search_invoices(session, actor, po_number=order["po_number"])["results"])


@router.post("/purchase-orders/{po_number}/{action}")
async def ask_cancel_or_close(po_number: str, action: str, request: Request, actor: Actor = Depends(signed_in_person),
                              session: Session = Depends(database_work)):
    form = await submitted_form(request)
    if action not in ("cancel", "close"):
        return go_to(f"/purchase-orders/{po_number}")
    reason = str(form.get("reason") or "")
    made, problem = send_request(request, actor, session, f"{action}_purchase_order", {"po_number": po_number, "reason": reason},
                         reason)
    if problem:
        flash(request, problem, "error")
    return go_to(f"/purchase-orders/{po_number}")


# ------------------------------------------------------------------------------------- goods receipts

@router.get("/goods-receipts")
def receipt_register(request: Request, actor: Actor = Depends(signed_in_person),
                     session: Session = Depends(database_work)):
    groups = dashboard_figures.goods_receipt_groups(session)
    tiles = [Tile("this_week", "Received this week", len(groups["this_week"]), "last 7 days"),
             Tile("partial_deliveries", "Partial deliveries", len(groups["partial_deliveries"]),
                  "order not complete yet", "amber"),
             Tile("not_yet_invoiced", "Not yet invoiced", len(groups["not_yet_invoiced"]), "goods in, bill to come",
                  "blue"),
             Tile("all", "All receipts", len(groups["all"]), "", "grey")]
    chosen = chosen_tile(request, tiles, "this_week")
    wanted = set(groups[chosen])
    text = (request.query_params.get("text") or "").strip().lower()
    rows = [{**receipt, "items_text": ", ".join(f"{line['item_code']} × {quantity(line['quantity_received'])}"
                                                for line in receipt["lines"])}
            for receipt in all_pages(lambda **page: goods_receipts.list_goods_receipts(session, actor, **page))
            if receipt["grn_number"] in wanted
            and (not text or text in f"{receipt['grn_number']} {receipt['po_number']} {receipt['supplier_name']}".lower())]
    if wants_csv(request):
        return csv_download("goods-receipts", RECEIPT_COLUMNS, rows)
    limit, offset = page_numbers(request)
    found = sliced(rows, offset, limit)
    listing = ListPage("Goods receipts", "What physically arrived at our stores, against which purchase order",
                       RECEIPT_COLUMNS, found["results"], found["total"], limit, offset, tiles, chosen,
                       "Search GRN, PO or supplier…",
                       actions=[("/goods-receipts/new", "+ Record goods received")] if can(actor, Permission.REQUEST_PURCHASING_CHANGES) else [])
    return show_list(request, actor, listing)


def receipt_form(request: Request, actor: Actor, session: Session, po_number: str | None, values: dict,
                 problem: str | None, status_code: int = 200):
    orders = session.scalars(select(PurchaseOrder).where(PurchaseOrder.status == PurchaseOrderStatus.OPEN)
                             .order_by(PurchaseOrder.po_number))
    context = {"page_title": "Record goods received",
               "page_subtitle": "Count what arrived. Never more than was ordered: extra goods go back.",
               "chooser": {"label": "Delivered against purchase order", "name": "po_number", "value": po_number,
                           "options": [(order.po_number, f"{order.po_number} · {order.supplier.name}")
                                       for order in orders]},
               "values": values, "problem": problem, "hidden": {}, "fields": [], "lines": None,
               "cancel_address": "/goods-receipts",
               "citations": ["procurement-policy.pdf §PR-5.1", "procurement-policy.pdf §PR-5.2"]}
    if po_number:
        order = purchase_orders.get_purchase_order(session, actor, po_number)
        quantities = values.get("quantity") or []
        context["hidden"] = {"po_number": order["po_number"]}
        context["fields"] = [
            {"name": "received_date", "label": "Received on", "type": "date", "value": today().isoformat(),
             "max": today().isoformat()},
            {"name": "notes", "label": "Notes (e.g. delivery challan number, condition)"},
            {"name": "reason", "label": "Anything the approver should know", "type": "textarea", "wide": True,
             "value": "Counted and checked at the stores."},
        ]
        context["lines"] = {
            "title": "Quantities received now (leave empty for items not in this delivery)",
            "headings": ["Item", "Description", "Ordered", "Received before", "Quantity now"],
            "rows": [{"cells": [line["item_code"], line["description"], line["quantity"], line["received"]],
                      "inputs": [{"name": "quantity", "label": f"Quantity of {line['item_code']} received",
                                  "value": quantities[position] if position < len(quantities) else ""}],
                      "hidden": {"item_code": line["item_code"]}}
                     for position, line in enumerate(order["lines"])]}
    return render(request, actor, "request_form.html", status_code=status_code, **context)


@router.get("/goods-receipts/new")
def new_receipt_form(request: Request, actor: Actor = Depends(signed_in_person),
                     session: Session = Depends(database_work)):
    return receipt_form(request, actor, session, request.query_params.get("po_number"), {}, None)


@router.post("/goods-receipts/new")
async def ask_receipt(request: Request, actor: Actor = Depends(signed_in_person), session: Session = Depends(database_work)):
    form = await submitted_form(request)
    values = {"po_number": form.get("po_number"), "received_date": form.get("received_date"),
              "notes": form.get("notes"), "lines": chosen_lines(form, "quantity_received")}
    made, problem = send_request(request, actor, session, "record_goods_receipt", values, str(form.get("reason") or ""))
    if problem:
        return receipt_form(request, actor, session, form.get("po_number"), form, problem, 422)
    return go_to(f"/approvals/{made.id}")
