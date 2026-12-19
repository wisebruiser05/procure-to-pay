"""routes_suppliers.py - the supplier master: the register, one supplier, and Procurement's requests
to add a supplier, change its details (or block it), or change its bank account.
"""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import Supplier
from procure_to_pay.rest_api.api_authentication import database_work
from procure_to_pay.services import change_requests, dashboard_figures, invoices, purchase_orders, suppliers
from procure_to_pay.services.access_control import Actor, Permission, can
from procure_to_pay.settings import today
from procure_to_pay.web_screens.page_rendering import (
    Column,
    ListPage,
    Tile,
    chosen_tile,
    csv_download,
    go_to,
    page_numbers,
    pending_request_columns,
    render,
    send_request,
    show_list,
    sliced,
    wants_csv,
)
from procure_to_pay.web_screens.signed_in_person import signed_in_person, submitted_form

router = APIRouter(include_in_schema=False)
SUPPLIER_COLUMNS = [
    Column("Supplier", "name", link="/suppliers/{supplier_id}", sub="gstin"),
    Column("ID", "supplier_id"),
    Column("State", "state"),
    Column("Terms (days)", "payment_terms_days"),
    Column("Status", "status", "status", sub="note"),
]
NEW_SUPPLIER_FIELDS = [
    {"name": "name", "label": "Legal name", "required": True, "wide": True},
    {"name": "gstin", "label": "GSTIN", "required": True, "pattern": "[0-9A-Za-z]{15}",
     "help": "15 characters; the check digit is verified."},
    {"name": "pan", "label": "PAN", "required": True, "pattern": "[A-Za-z]{5}[0-9]{4}[A-Za-z]",
     "help": "Must match characters 3–12 of the GSTIN."},
    {"name": "address", "label": "Registered address", "required": True, "wide": True},
    {"name": "contact_name", "label": "Contact person", "required": True},
    {"name": "contact_phone", "label": "Contact phone", "type": "tel", "required": True},
    {"name": "contact_email", "label": "Contact email", "type": "email", "required": True},
    {"name": "payment_terms_days", "label": "Payment terms (days)", "type": "number", "value": "30"},
    {"name": "bank_name", "label": "Bank and branch", "required": True},
    {"name": "bank_account_number", "label": "Bank account number", "required": True},
    {"name": "bank_ifsc", "label": "IFSC", "required": True, "pattern": "[A-Za-z]{4}0[A-Za-z0-9]{6}"},
    {"name": "reason", "label": "Why we need this supplier", "type": "textarea", "wide": True, "required": True},
]


@router.get("/suppliers")
def supplier_register(request: Request, actor: Actor = Depends(signed_in_person),
                      session: Session = Depends(database_work)):
    figures = dashboard_figures.supplier_figures(session, actor)
    tiles = [Tile("active", "Active", figures["active"], "orders and payments allowed"),
             Tile("pending_approval", "Waiting for approval", figures["pending_approval"], "new suppliers", "amber"),
             Tile("blocked", "Blocked", figures["blocked"], "no orders, no payments", "red"),
             Tile("bank_changed", "Bank changed (30 days)", figures["bank_changed"], "check before paying", "blue"),
             Tile("all", "All suppliers", figures["all"], "", "grey")]
    chosen = chosen_tile(request, tiles, "active")
    limit, offset = page_numbers(request)
    text = request.query_params.get("text") or None
    if chosen == "pending_approval":
        found = change_requests.list_requests(session, actor, status="pending", request_type="create_supplier",
                                              limit=limit, offset=offset)
        columns, rows = pending_request_columns("New supplier"), found["results"]
    else:
        everything = suppliers.search_suppliers(session, actor, text=text, limit=50)["results"]
        rows = [{**row, "note": "Bank account changed recently" if row["bank_changed_recently"] else
                 row["status_reason"] or ""} for row in everything
                if chosen == "all" or row["status"] == chosen or (chosen == "bank_changed" and row["bank_changed_recently"])]
        columns, found = SUPPLIER_COLUMNS, sliced(rows, offset, limit)
    if wants_csv(request):
        return csv_download("suppliers", columns, rows)
    listing = ListPage("Suppliers", "The supplier master: who we buy from, their GST details and bank accounts",
                       columns, found["results"], found["total"], limit, offset, tiles, chosen,
                       "Search name, ID or GSTIN…",
                       actions=[("/suppliers/new", "+ New supplier")] if can(actor, Permission.REQUEST_SUPPLIER_CHANGES) else [])
    return show_list(request, actor, listing)


@router.get("/suppliers/new")
def new_supplier_form(request: Request, actor: Actor = Depends(signed_in_person)):
    return supplier_form(request, actor, "new", {}, None)


def supplier_form(request: Request, actor: Actor, kind: str, values: dict, problem: str | None,
                  supplier: dict | None = None, status_code: int = 200):
    if kind == "new":
        title, fields = "New supplier", NEW_SUPPLIER_FIELDS
        intro = "A new supplier exists only after a Manager approves this request."
        citations = ["supplier-master-data-policy.pdf §SM-2.1", "supplier-master-data-policy.pdf §SM-2.2"]
        cancel = "/suppliers"
    elif kind == "edit":
        title = f"Change {supplier['name']}"
        intro = "Blocking stops new orders and payments. Bank details are changed with a separate, verified request."
        fields = [
            {"name": "name", "label": "Legal name", "value": supplier["name"], "wide": True},
            {"name": "address", "label": "Registered address", "value": supplier["address"], "wide": True},
            {"name": "contact_name", "label": "Contact person", "value": supplier["contact"]["name"]},
            {"name": "contact_phone", "label": "Contact phone", "value": supplier["contact"]["phone"]},
            {"name": "contact_email", "label": "Contact email", "value": supplier["contact"]["email"]},
            {"name": "payment_terms_days", "label": "Payment terms (days)", "type": "number",
             "value": supplier["payment_terms_days"]},
            {"name": "status", "label": "Status", "type": "select", "value": supplier["status"],
             "options": [("active", "Active"), ("blocked", "Blocked")]},
            {"name": "status_reason", "label": "Reason for the status", "value": supplier["status_reason"] or ""},
            {"name": "reason", "label": "Why this change", "type": "textarea", "wide": True, "required": True},
        ]
        citations, cancel = ["supplier-master-data-policy.pdf §SM-3.1"], f"/suppliers/{supplier['supplier_id']}"
    else:
        title = f"Change the bank account of {supplier['name']}"
        intro = ("Before asking: call the supplier back on the phone number ALREADY in the master data (not one from "
                 f"the letter or e-mail) and confirm the new account. Number on file: {supplier['contact']['phone']}.")
        fields = [
            {"name": "bank_name", "label": "New bank and branch", "required": True},
            {"name": "bank_account_number", "label": "New account number", "required": True},
            {"name": "bank_ifsc", "label": "New IFSC", "required": True, "pattern": "[A-Za-z]{4}0[A-Za-z0-9]{6}"},
            {"name": "called_by", "label": "Call-back made by", "value": actor.full_name, "required": True},
            {"name": "phone_number", "label": "Number called", "type": "tel", "required": True,
             "help": "Must be the number on file."},
            {"name": "called_at", "label": "When the call was made", "type": "datetime-local", "required": True,
             "max": f"{today().isoformat()}T23:59"},
            {"name": "call_notes", "label": "What was confirmed, and with whom", "type": "textarea", "wide": True},
            {"name": "reason", "label": "Why the account changes (e.g. the supplier's letter)", "type": "textarea",
             "wide": True, "required": True},
        ]
        citations = ["supplier-master-data-policy.pdf §SM-4.1", "supplier-master-data-policy.pdf §SM-4.2"]
        cancel = f"/suppliers/{supplier['supplier_id']}"
    return render(request, actor, "request_form.html", status_code=status_code, page_title=title,
                  page_subtitle="Procurement asks; a Manager decides.", intro=intro, fields=fields, values=values,
                  hidden={}, problem=problem, citations=citations, cancel_address=cancel)


@router.post("/suppliers/new")
async def ask_new_supplier(request: Request, actor: Actor = Depends(signed_in_person),
                           session: Session = Depends(database_work)):
    form = await submitted_form(request)
    values = {key: form.get(key) for key in [field["name"] for field in NEW_SUPPLIER_FIELDS] if key != "reason"}
    return send(request, actor, session, "create_supplier", {"supplier": values}, form,
                lambda problem: supplier_form(request, actor, "new", form, problem, status_code=422))


def send(request: Request, actor: Actor, session: Session, request_type: str, values: dict, form: dict, on_problem):
    """Submit the form's request; on a problem, show the form again with the explanation."""
    made, problem = send_request(request, actor, session, request_type, values, str(form.get("reason") or ""))
    return go_to(f"/approvals/{made.id}") if made else on_problem(problem)


@router.get("/suppliers/{supplier_id}")
def supplier_detail(supplier_id: str, request: Request, actor: Actor = Depends(signed_in_person),
                    session: Session = Depends(database_work)):
    supplier = suppliers.get_supplier(session, actor, supplier_id)
    account = supplier["bank"]["account_number"] or ""
    pending = [item for item in change_requests.list_requests(session, actor, status="pending", limit=50)["results"]
               if item["target_reference"] == supplier["supplier_id"]]
    return render(request, actor, "supplier_detail.html", page_title=supplier["name"],
                  page_subtitle=f"{supplier['supplier_id']} · GSTIN {supplier['gstin']}", supplier=supplier,
                  masked_account=("****" + account[-4:]) if account else "—", pending=pending,
                  orders=purchase_orders.search_purchase_orders(session, actor, supplier_id=supplier["supplier_id"],
                                                                limit=10)["results"],
                  recent_invoices=invoices.search_invoices(session, actor, supplier_id=supplier["supplier_id"],
                                                           limit=10)["results"],
                  may_request=can(actor, Permission.REQUEST_SUPPLIER_CHANGES))


@router.get("/suppliers/{supplier_id}/edit")
def edit_supplier_form(supplier_id: str, request: Request, actor: Actor = Depends(signed_in_person),
                       session: Session = Depends(database_work)):
    return supplier_form(request, actor, "edit", {}, None, suppliers.get_supplier(session, actor, supplier_id))


@router.post("/suppliers/{supplier_id}/edit")
async def ask_supplier_change(supplier_id: str, request: Request, actor: Actor = Depends(signed_in_person),
                              session: Session = Depends(database_work)):
    form = await submitted_form(request)
    supplier = suppliers.get_supplier(session, actor, supplier_id)
    record = session.get(Supplier, supplier["supplier_id"])
    changes = {key: form.get(key) for key in ("name", "address", "contact_name", "contact_phone", "contact_email",
                                               "payment_terms_days", "status", "status_reason")
               if form.get(key) is not None and str(form.get(key)) != str(getattr(record, key) or "")}
    if "payment_terms_days" in changes:
        changes["payment_terms_days"] = int(changes["payment_terms_days"] or 0)
    return send(request, actor, session, "update_supplier", {"supplier_id": supplier["supplier_id"], "changes": changes},
                form, lambda problem: supplier_form(request, actor, "edit", form, problem, supplier, 422))


@router.get("/suppliers/{supplier_id}/bank")
def bank_change_form(supplier_id: str, request: Request, actor: Actor = Depends(signed_in_person),
                     session: Session = Depends(database_work)):
    return supplier_form(request, actor, "bank", {}, None, suppliers.get_supplier(session, actor, supplier_id))


@router.post("/suppliers/{supplier_id}/bank")
async def ask_bank_change(supplier_id: str, request: Request, actor: Actor = Depends(signed_in_person),
                          session: Session = Depends(database_work)):
    form = await submitted_form(request)
    supplier = suppliers.get_supplier(session, actor, supplier_id)
    called_at = str(form.get("called_at") or "")
    if called_at and len(called_at) == 16:  # a browser's "2026-12-18T15:00": Indian time
        called_at += ":00+05:30"
    values = {"supplier_id": supplier["supplier_id"], "bank_name": form.get("bank_name"),
              "bank_account_number": form.get("bank_account_number"), "bank_ifsc": form.get("bank_ifsc"),
              "verification": {"called_by": form.get("called_by"), "phone_number": form.get("phone_number"),
                               "called_at": called_at, "notes": form.get("call_notes")}}
    return send(request, actor, session, "change_supplier_bank_account", values, form,
                lambda problem: supplier_form(request, actor, "bank", form, problem, supplier, 422))
