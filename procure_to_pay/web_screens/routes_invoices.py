"""routes_invoices.py - the invoice register, one invoice in full, recording an invoice by hand,
asking to change its status, and a Manager approving it for payment.
"""

from decimal import Decimal

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from procure_to_pay.audit import audit_log
from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import ROUTING_STATUSES, ChangeRequest, PurchaseOrder, PurchaseOrderStatus, Supplier
from procure_to_pay.rest_api.api_authentication import database_work
from procure_to_pay.services import change_requests, dashboard_figures, invoice_approvals, invoices, purchase_orders
from procure_to_pay.services.access_control import Actor, Permission, can
from procure_to_pay.services.errors import BusinessRuleError, NotAllowed
from procure_to_pay.settings import get_settings, today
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
    render,
    show_list,
    status_label,
    wants_csv,
)
from procure_to_pay.web_screens.signed_in_person import signed_in_person, submitted_form

router = APIRouter(include_in_schema=False)
INVOICE_COLUMNS = [
    Column("Invoice", "invoice_number", link="/invoices/{invoice_id}", sub="supplier_name"),
    Column("Invoice date", "invoice_date", "date"),
    Column("PO", "po_number", link="/purchase-orders/{po_number}"),
    Column("Total (incl. GST)", "total_amount", "money"),
    Column("Due", "due_date", "date"),
    Column("Status", "status", "status"),
]
TILE_FILTERS = {"ready_for_approval": {"status": "ready_for_approval"}, "on_hold": {"status": "on_hold"},
                "exception": {"status": "exception"}, "duplicate": {"status": "duplicate"},
                "due_this_week": {"due_within_days": 7}, "overdue": {"overdue": True}, "all": {}}
REVIEWED_EVENTS = {"change_requested", "request_decided", "invoice_approved", "invoice_rejected", "refusal", "rule_failed"}


@router.get("/invoices")
def invoice_register(request: Request, actor: Actor = Depends(signed_in_person),
                     session: Session = Depends(database_work)):
    figures = dashboard_figures.invoice_figures(session, actor)

    def tile(key, label, tone):
        count, total = figures[key]
        return Tile(key, label, count, money(total), tone)

    tiles = [tile("ready_for_approval", "Ready for approval", "teal"), tile("on_hold", "On hold", "amber"),
             tile("exception", "Exception", "red"), tile("duplicate", "Duplicate", "grey"),
             tile("due_this_week", "Due in 7 days", "blue"), tile("overdue", "Overdue", "red"),
             tile("all", "All invoices", "grey")]
    default = {"Manager": "ready_for_approval", "Analyst": "on_hold"}.get(actor.role, "all")
    chosen = chosen_tile(request, tiles, default)
    filters = {**TILE_FILTERS[chosen], "text": request.query_params.get("text") or None,
               "supplier_id": request.query_params.get("supplier_id") or None}

    def fetch(limit, offset, **chosen_filters):
        return invoices.search_invoices(session, actor, limit=limit, offset=offset, **chosen_filters)

    if wants_csv(request):
        return csv_download("invoices", INVOICE_COLUMNS + [Column("Supplier", "supplier_name")],
                            all_pages(fetch, **filters))
    limit, offset = page_numbers(request)
    found = fetch(limit, offset, **filters)
    suppliers = [(supplier.id, supplier.name) for supplier in session.scalars(select(Supplier).order_by(Supplier.name))]
    listing = ListPage("Invoices", "Every supplier invoice recorded, with the status the checks and policy gave it",
                       INVOICE_COLUMNS, found["results"], found["total"], found["limit"], offset, tiles, chosen,
                       "Search invoice number, supplier or PO…",
                       filters=[{"name": "supplier_id", "label": "Supplier", "options": suppliers}],
                       actions=[("/invoices/new", "+ Record an invoice")]
                       if can(actor, Permission.REQUEST_INVOICE_CHANGES) else [])
    return show_list(request, actor, listing)


def step_trail(session: Session, details: dict) -> list[dict]:
    """Received → checked → recorded → approval 1 (→ approval 2) → approved, as the invoice stands."""
    status, progress = details["status"], details["approval_progress"]
    checks = details["check_results"]
    passed = sum(1 for check in checks if check["passed"])
    via = details["recorded_via_channel"] + (f" · run {details['run_id']}" if details["run_id"] else "")
    steps = [{"what": "Received", "who": f"via {via}", "state": "done"},
             {"what": "Checked", "who": f"{passed} of {len(checks)} checks passed",
              "state": "done" if passed == len(checks) else "now"}]
    request = session.get(ChangeRequest, details["recorded_from_request_id"]) \
        if details["recorded_from_request_id"] else None
    decided_by = request and change_requests.request_details(session, request)["decided_by"]
    steps.append({"what": "Recorded", "who": f"request #{request.id} approved by {decided_by}" if request
                  else "from the company's history", "state": "done"})
    if status in ("on_hold", "exception", "duplicate"):
        steps.append({"what": status_label(status), "who": "an Analyst must resolve it first", "state": "stop"})
    given = progress["approvals"]
    for number in range(1, progress["needed"] + 1):
        if number <= len(given):
            steps.append({"what": f"Approval {number} of {progress['needed']}", "who": given[number - 1]["approver"],
                          "state": "done"})
        elif progress["rejection"]:
            steps.append({"what": "Rejected", "who": progress["rejection"]["by"], "state": "stop"})
            break
        else:
            steps.append({"what": f"Approval {number} of {progress['needed']}",
                          "who": "a different Manager" if number > 1 else "a Manager",
                          "state": "now" if status == "ready_for_approval" and number == len(given) + 1 else "todo"})
    steps.append({"what": "Paid" if status == "paid" else "Approved for payment",
                  "who": "", "state": "done" if status in ("approved", "paid") else "todo"})
    return steps


@router.get("/invoices/new")
def record_invoice_form(request: Request, actor: Actor = Depends(signed_in_person),
                        session: Session = Depends(database_work)):
    return invoice_form(request, actor, session, request.query_params.get("po_number"), {}, None)


def invoice_form(request: Request, actor: Actor, session: Session, po_number: str | None, values: dict,
                 problem: str | None, status_code: int = 200):
    orders = session.scalars(select(PurchaseOrder).where(PurchaseOrder.status == PurchaseOrderStatus.OPEN)
                             .order_by(PurchaseOrder.po_number))
    context = {"page_title": "Record an invoice by hand",
               "page_subtitle": "For a paper or e-mailed invoice. The same checks run as for the AI agent's requests.",
               "chooser": {"label": "Which purchase order does the invoice quote?", "name": "po_number",
                           "value": po_number, "options": [(order.po_number, f"{order.po_number} · {order.supplier.name}")
                                                           for order in orders]},
               "values": values, "problem": problem, "hidden": {}, "fields": [], "lines": None,
               "cancel_address": "/invoices", "citations": ["ap-policy.pdf §AP-3.1", "ap-policy.pdf §AP-7.1"]}
    if po_number:
        order = purchase_orders.existing_purchase_order(session, po_number)
        details = purchase_orders.purchase_order_details(session, order)
        supplier = order.supplier
        context["hidden"] = {"po_number": order.po_number}
        context["fields"] = [
            {"name": "invoice_number", "label": "Invoice number (as printed)", "required": True},
            {"name": "invoice_date", "label": "Invoice date", "type": "date", "required": True,
             "max": today().isoformat()},
            {"name": "supplier_gstin", "label": "Supplier GSTIN on the invoice", "value": supplier.gstin,
             "required": True, "help": f"Master data: {supplier.gstin}"},
            {"name": "place_of_supply_state_code", "label": "Place of supply (state code)", "value": "27",
             "help": "27 = Maharashtra (our state)"},
            {"name": "subtotal", "label": "Subtotal before GST (₹)", "type": "number", "step": "0.01", "required": True},
            {"name": "cgst_amount", "label": "CGST (₹)", "type": "number", "step": "0.01", "value": "0"},
            {"name": "sgst_amount", "label": "SGST (₹)", "type": "number", "step": "0.01", "value": "0"},
            {"name": "igst_amount", "label": "IGST (₹)", "type": "number", "step": "0.01", "value": "0"},
            {"name": "total_amount", "label": "Invoice total (₹)", "type": "number", "step": "0.01", "required": True},
            {"name": "routing_status", "label": "Proposed status", "type": "select", "required": True,
             "options": [(status, status_label(status)) for status in ROUTING_STATUSES],
             "help": "The system refuses READY FOR APPROVAL for a duplicate, a GST failure or a blocked supplier."},
            {"name": "reason", "label": "Why this status", "type": "textarea", "wide": True, "required": True},
        ]
        quantities, prices = values.get("quantity") or [], values.get("unit_price") or []
        context["lines"] = {
            "title": "Lines as printed on the invoice (leave the quantity empty for items not invoiced)",
            "headings": ["Item", "Description", "Ordered", "Received", "Invoiced so far", "PO price", "Quantity",
                         "Unit price (₹)"],
            "rows": [{"cells": [line["item_code"], line["description"], line["quantity"], line["received"],
                                line["invoiced"], money(line["unit_price"])],
                      "inputs": [{"name": "quantity", "label": f"Quantity of {line['item_code']}",
                                  "value": quantities[position] if position < len(quantities) else ""},
                                 {"name": "unit_price", "label": f"Unit price of {line['item_code']}", "step": "0.01",
                                  "value": prices[position] if position < len(prices) else line["unit_price"]}],
                      "hidden": {"item_code": line["item_code"], "description": line["description"]}}
                     for position, line in enumerate(details["lines"])]}
    return render(request, actor, "request_form.html", status_code=status_code, **context)


def as_list(value) -> list:
    return value if isinstance(value, list) else [value]


@router.post("/invoices/new")
async def record_invoice(request: Request, actor: Actor = Depends(signed_in_person),
                         session: Session = Depends(database_work)):
    form = await submitted_form(request)
    po_number = str(form.get("po_number") or "")
    try:
        order = purchase_orders.existing_purchase_order(session, po_number)
        lines = [{"line_number": number, "item_code": code, "description": description, "quantity": quantity,
                  "unit_price": price}
                 for number, (code, description, quantity, price) in enumerate(
                     (row for row in zip(as_list(form.get("item_code")), as_list(form.get("description")),
                                         as_list(form.get("quantity")), as_list(form.get("unit_price")))
                      if str(row[2]).strip() and Decimal(str(row[2])) > 0), start=1)]
        invoice = {key: form.get(key) for key in ("invoice_number", "invoice_date", "supplier_gstin",
                                                  "place_of_supply_state_code", "subtotal", "cgst_amount",
                                                  "sgst_amount", "igst_amount", "total_amount")}
        invoice.update({"supplier_id": order.supplier_id, "po_number": order.po_number, "lines": lines})
        made = change_requests.submit_request(session, actor, "record_invoice",
                                              {"invoice": invoice, "routing_status": form.get("routing_status"),
                                               "file_name": None}, str(form.get("reason") or ""))
        session.commit()
    except (BusinessRuleError, NotAllowed, ArithmeticError) as problem:
        session.rollback()
        message = str(problem) if not isinstance(problem, ArithmeticError) else "A quantity is not a number."
        return invoice_form(request, actor, session, po_number, form, message, 422)
    flash(request, f"Request #{made.id} sent: {made.summary}. An Analyst or Manager will decide on it.")
    return go_to(f"/approvals/{made.id}")


@router.get("/invoices/{invoice_id}")
def invoice_detail(invoice_id: int, request: Request, actor: Actor = Depends(signed_in_person),
                   session: Session = Depends(database_work)):
    details = invoices.get_invoice(session, actor, invoice_id)
    events = [event for event in audit_log.search_events(session, actor, text=details["invoice_number"],
                                                          limit=40)["results"]
              if event["event_type"] in REVIEWED_EVENTS] if can(actor, Permission.VIEW_AUDIT_LOG) else []
    already_approved = any(item["approver"] == actor.full_name for item in details["approval_progress"]["approvals"])
    can_approve = (can(actor, Permission.APPROVE_INVOICES_FOR_PAYMENT) and details["status"] == "ready_for_approval"
                   and not already_approved)
    can_change_status = (can(actor, Permission.REQUEST_INVOICE_CHANGES) and details["status"] in ROUTING_STATUSES
                         and not details["approval_progress"]["approvals"])
    return render(request, actor, "invoice_detail.html", page_title=f"Invoice {details['invoice_number']}",
                  page_subtitle=f"{details['supplier_name']} · {money(details['total_amount'])}", invoice=details,
                  steps=step_trail(session, details), events=events, can_approve=can_approve,
                  already_approved=already_approved, can_change_status=can_change_status,
                  high_value=details["approval_progress"]["needed"] == 2,
                  threshold=get_settings().high_value_invoice_threshold,
                  status_choices=[(status, status_label(status)) for status in ROUTING_STATUSES
                                  if status != details["status"]])


@router.post("/invoices/{invoice_id}/decide")
async def decide_on_invoice(invoice_id: int, request: Request, actor: Actor = Depends(signed_in_person)):
    form = await submitted_form(request)
    try:
        with database_session() as session:
            if form.get("decision") == "reject":
                invoice_approvals.reject_invoice(session, actor, invoice_id, str(form.get("note") or ""))
                flash(request, "Invoice rejected. It will not be paid.", "info")
            else:
                result = invoice_approvals.approve_invoice(session, actor, invoice_id, str(form.get("note") or ""))
                flash(request, f"Approval {result['approval']} recorded." + (
                    " The invoice is approved for payment." if result["status"] == "approved"
                    else " A second, different Manager must also approve."))
    except (NotAllowed, BusinessRuleError) as problem:
        flash(request, str(problem), "error")
    return go_to(f"/invoices/{invoice_id}")


@router.post("/invoices/{invoice_id}/status")
async def ask_status_change(invoice_id: int, request: Request, actor: Actor = Depends(signed_in_person)):
    form = await submitted_form(request)
    try:
        with database_session() as session:
            made = change_requests.submit_request(session, actor, "update_invoice_status",
                                                  {"invoice_id": invoice_id, "new_status": form.get("new_status")},
                                                  str(form.get("reason") or ""))
            flash(request, f"Request #{made.id} sent: {made.summary}.")
    except (NotAllowed, BusinessRuleError) as problem:
        flash(request, str(problem), "error")
    return go_to(f"/invoices/{invoice_id}")
