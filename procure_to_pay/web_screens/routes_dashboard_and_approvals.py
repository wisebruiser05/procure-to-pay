"""routes_dashboard_and_approvals.py - the home dashboard, and the approvals queue where a second
person decides every requested change.

Deciding is only possible here, signed in on the screens: never through an API key or an AI agent.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from procure_to_pay.audit import audit_log
from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import ApiKey, PurchaseOrder, Supplier
from procure_to_pay.rest_api.api_authentication import database_work
from procure_to_pay.services import change_requests, dashboard_figures, invoices
from procure_to_pay.services.access_control import Actor
from procure_to_pay.settings import INDIA
from procure_to_pay.services.errors import BusinessRuleError, NotAllowed
from procure_to_pay.services.invoice_checks import run_invoice_checks
from procure_to_pay.services.invoice_facts import InvoiceFacts
from procure_to_pay.web_screens.page_rendering import (
    Column,
    ListPage,
    Tile,
    all_pages,
    show_list,
    chosen_tile,
    csv_download,
    flash,
    go_to,
    money,
    page_address,
    page_numbers,
    render,
    status_label,
    wants_csv,
)
from procure_to_pay.web_screens.signed_in_person import safe_return_address, signed_in_person, submitted_form

router = APIRouter(include_in_schema=False)
VALUE_LABELS = {"po_number": "PO", "supplier_id": "Supplier", "gstin": "GSTIN", "pan": "PAN", "bank_ifsc": "IFSC"}


def greeting() -> str:
    hour = datetime.now(INDIA).hour
    return "Good morning" if hour < 12 else "Good afternoon" if hour < 17 else "Good evening"


# ------------------------------------------------------------------------------------- rows shared by pages

def request_row(actor: Actor, item: dict) -> dict:
    """A change request as a table row, with the buttons this person may use."""
    actions = []
    if item["status"] == "pending":
        if item["requested_by"] == actor.full_name:
            actions.append({"lock": "You asked for this, so someone else must decide."})
        elif actor.role in item["can_be_decided_by"]:
            actions += [{"post": f"/approvals/{item['request_id']}/decide", "label": "Approve", "style": "primary",
                         "confirm": f"Approve request #{item['request_id']}: {item['summary']}?"},
                        {"href": f"/approvals/{item['request_id']}", "label": "Review"}]
        else:
            actions.append({"lock": f"Waiting for {' or '.join(item['can_be_decided_by'])}"})
    via = item["requested_via"] if not item["agent_name"] else f"{item['requested_via']} · {item['agent_name']}"
    return {**item, "type_label": status_label(item["request_type"]), "via": via.upper() if via == "screen" else via,
            "_actions": actions, "decided": item.get("decided_by") and f"{item['decided_by']} · {item['result_summary']}"}


def payment_rows(session: Session, actor: Actor) -> list[dict]:
    """READY FOR APPROVAL invoices this Manager may approve for payment."""
    rows = []
    for invoice in dashboard_figures.invoices_waiting_for_payment_approval(session, actor):
        given = sum(1 for approval in invoice.approvals if approval.decision == "approved")
        rows.append({"invoice_id": invoice.id, "invoice_number": invoice.invoice_number,
                     "supplier_name": invoice.supplier.name, "total_amount": invoice.total_amount,
                     "due_date": invoice.due_date, "step": f"Approval {given + 1} of {invoices.approvals_needed(invoice)}"})
    return rows


# ------------------------------------------------------------------------------------- dashboard

@router.get("/")
def dashboard(request: Request, actor: Actor = Depends(signed_in_person), session: Session = Depends(database_work)):
    if actor.role == "Admin":
        return admin_dashboard(request, actor, session)
    invoice_figures = dashboard_figures.invoice_figures(session, actor)
    request_figures = dashboard_figures.request_figures(session, actor)
    payments = payment_rows(session, actor)
    if actor.role == "Procurement":
        orders = dashboard_figures.purchase_order_figures(session, actor)
        suppliers = dashboard_figures.supplier_figures(session, actor)
        tiles = [Tile("my_pending", "My requests waiting", request_figures["my_pending"], "for a Manager's decision"),
                 Tile("open_awaiting", "Orders awaiting delivery", orders["open_awaiting"], "open, nothing received", "blue"),
                 Tile("partially_received", "Partly delivered", orders["partially_received"], "rest still to come", "amber"),
                 Tile("blocked", "Blocked suppliers", suppliers["blocked"], "no new orders", "red")]
        default = "my_pending"
    else:
        overdue = dashboard_figures.oldest_overdue(session)
        tiles = [Tile("waiting_for_me", "Waiting for my decision", request_figures["waiting_for_me"] + len(payments),
                      "requests and payments"),
                 Tile("on_hold", "Invoices on hold", invoice_figures["on_hold"][0],
                      f"{money(invoice_figures['on_hold'][1])} held", "amber"),
                 Tile("due_this_week", "Payables due in 7 days", invoice_figures["due_this_week"][0],
                      money(invoice_figures["due_this_week"][1]), "blue"),
                 Tile("overdue", "Overdue", invoice_figures["overdue"][0],
                      f"{money(invoice_figures['overdue'][1])}" + (f" · {overdue.supplier.name}" if overdue else ""), "red")]
        default = "waiting_for_me"
    chosen = chosen_tile(request, tiles, default)
    rows = dashboard_rows(session, actor, chosen, payments)
    by_status = [(status_label(status), invoice_figures[status][0]) for status in
                 ("ready_for_approval", "on_hold", "exception", "duplicate", "approved", "paid", "rejected")]
    return render(request, actor, "dashboard.html", page_title=f"{greeting()}, {actor.full_name.split()[0]}",
                  page_subtitle=f"{actor.role} · Accounts Payable", tiles=tiles, chosen=chosen, rows=rows,
                  tile_address=lambda key: page_address(request, kpi=key), by_status=by_status,
                  on_hold_reasons=dashboard_figures.why_on_hold(session, actor),
                  waiting_for_me=request_figures["waiting_for_me"] + len(payments))


def dashboard_rows(session: Session, actor: Actor, chosen: str, payments: list[dict]) -> list[dict]:
    """The table under the tiles, in one shape: what, kind, who, amount, when, link."""
    def invoice_row(item):
        return {"what": f"{item['invoice_number']} · {item['supplier_name']}", "status": item["status"],
                "kind": status_label(item["status"]), "who": "", "amount": item["total_amount"],
                "when": item["due_date"], "href": f"/invoices/{item['invoice_id']}"}

    def request_as_row(item):
        return {"what": item["summary"], "status": "pending", "kind": status_label(item["request_type"]),
                "who": item["requested_by"] + (f" (via {item['agent_name']})" if item["agent_name"] else ""),
                "amount": None, "when": item["requested_at"], "href": f"/approvals/{item['request_id']}"}

    if chosen == "waiting_for_me":
        found = change_requests.list_requests(session, actor, waiting_for_me=True, limit=10)["results"]
        rows = [request_as_row(item) for item in found]
        rows += [{"what": f"{item['invoice_number']} · {item['supplier_name']}", "status": "ready_for_approval",
                  "kind": f"Payment · {item['step']}", "who": "", "amount": item["total_amount"],
                  "when": item["due_date"], "href": f"/invoices/{item['invoice_id']}"}
                 for item in payments]
        return rows
    if chosen == "my_pending":
        found = change_requests.list_requests(session, actor, requested_by_me=True, status="pending", limit=10)
        return [request_as_row(item) for item in found["results"]]
    if chosen in ("on_hold", "due_this_week", "overdue"):
        filters = {"on_hold": {"status": "on_hold"}, "due_this_week": {"due_within_days": 7},
                   "overdue": {"overdue": True}}[chosen]
        return [invoice_row(item) for item in invoices.search_invoices(session, actor, limit=10, **filters)["results"]]
    if chosen in ("open_awaiting", "partially_received"):
        rows = []
        for order in session.scalars(select(PurchaseOrder).order_by(PurchaseOrder.po_number.desc())):
            if dashboard_figures.purchase_order_stage(order) == chosen:
                rows.append({"what": f"{order.po_number} · {order.supplier.name}", "status": chosen,
                             "kind": status_label(chosen), "who": "", "amount": order.total_before_tax,
                             "when": order.expected_delivery_date, "href": f"/purchase-orders/{order.po_number}"})
        return rows[:10]
    return [{"what": f"{supplier.id} · {supplier.name}", "status": "blocked", "kind": "Blocked",
             "who": supplier.status_reason or "", "amount": None, "when": None, "href": f"/suppliers/{supplier.id}"}
            for supplier in session.scalars(select(Supplier).where(Supplier.status == "blocked"))]


def admin_dashboard(request: Request, actor: Actor, session: Session):
    users = dashboard_figures.user_figures(session, actor)
    audit = dashboard_figures.audit_figures(session, actor)
    keys = len([key for key in session.scalars(select(ApiKey)) if key.revoked_at is None])
    tiles = [Tile("users", "Active people", users["active_users"], f"of {users['all_users']} accounts"),
             Tile("keys", "API keys in use", keys, "for programs and agents", "blue"),
             Tile("refusals", "Refusals (all time)", audit["refusals"], "role or rule said no", "red"),
             Tile("today", "Audit events today", audit["today"], "every look-up and decision", "grey")]
    events = audit_log.search_events(session, actor, outcome="refused" if request.query_params.get("kpi") == "refusals"
                                     else None, limit=12)["results"]
    return render(request, actor, "dashboard.html", page_title=f"{greeting()}, {actor.full_name.split()[0]}",
                  page_subtitle="Admin · people, API keys and the audit log", tiles=tiles,
                  chosen=chosen_tile(request, tiles, "users"), admin_events=events,
                  tile_address=lambda key: {"users": "/admin/users", "keys": "/admin/users#keys",
                                            "refusals": "/audit-log?kpi=refusals", "today": "/audit-log"}[key])


# ------------------------------------------------------------------------------------- approvals queue

APPROVAL_COLUMNS = [
    Column("#", "request_id", link="/approvals/{request_id}"),
    Column("Request", "summary", sub="reason"),
    Column("Type", "type_label"),
    Column("Requested by", "requested_by", sub="via"),
    Column("Rules cited", "policy_citations", "citations"),
    Column("Asked", "requested_at", "date"),
    Column("Status", "status", "status", sub="decided"),
    Column("", "_actions", "actions"),
]


@router.get("/approvals")
def approvals(request: Request, actor: Actor = Depends(signed_in_person), session: Session = Depends(database_work)):
    figures = dashboard_figures.request_figures(session, actor)
    payments = payment_rows(session, actor)
    tiles = [Tile("waiting_for_me", "Waiting for me", figures["waiting_for_me"] + len(payments),
                  f"{len(payments)} payment approval{'s' if len(payments) != 1 else ''}" if payments else "requests I may decide"),
             Tile("all_pending", "All pending", figures["all_pending"], "anyone's decision", "amber"),
             Tile("requested_by_me", "Requested by me", figures["requested_by_me"], "and what happened", "blue"),
             Tile("decided_this_week", "Decided (7 days)", figures["decided_this_week"], "approved or rejected", "grey")]
    chosen = chosen_tile(request, tiles, "requested_by_me" if actor.role == "Procurement" else "waiting_for_me")
    filters = {"waiting_for_me": {"waiting_for_me": True}, "all_pending": {"status": "pending"},
               "requested_by_me": {"requested_by_me": True}, "decided_this_week": {"decided_within_days": 7}}[chosen]
    if request.query_params.get("request_type"):
        filters["request_type"] = request.query_params["request_type"]
    limit, offset = page_numbers(request)

    def fetch(limit, offset, **chosen_filters):
        return change_requests.list_requests(session, actor, limit=limit, offset=offset, **chosen_filters)

    found = fetch(limit, offset, **filters)
    text = (request.query_params.get("text") or "").strip().lower()
    rows = [request_row(actor, item) for item in found["results"]
            if not text or text in f"{item['summary']} {item['target_reference']} {item['requested_by']}".lower()]
    if wants_csv(request):
        return csv_download("approvals", APPROVAL_COLUMNS[:-1], [request_row(actor, item) for item in all_pages(fetch, **filters)])
    listing = ListPage("Approvals", "Every change waits here until a second person decides. Programs and AI agents "
                       "can ask, never approve.", APPROVAL_COLUMNS, rows, found["total"] if not text else len(rows),
                       limit, offset, tiles, chosen, "Search request, supplier, PO, invoice or person…",
                       filters=[{"name": "request_type", "label": "Type",
                                 "options": [(kind, status_label(kind)) for kind in change_requests.REQUEST_HANDLERS]}],
                       empty_message="Nothing here. All caught up.")
    return show_list(request, actor, listing, "approvals.html", payments=payments if chosen == "waiting_for_me" else [])


def describe_values(values: dict, prefix: str = "") -> tuple[list[tuple[str, str]], list[dict]]:
    """Proposed or previous values as (label, value) rows, plus any lines as a small table."""
    facts, lines = [], []
    for key, value in (values or {}).items():
        if key in ("check_results",):
            continue
        if key == "lines" and isinstance(value, list):
            lines = value
        elif isinstance(value, dict):
            more_facts, more_lines = describe_values(value, f"{prefix}{key.replace('_', ' ')} › ")
            facts += more_facts
            lines = lines or more_lines
        elif value not in (None, ""):
            label = VALUE_LABELS.get(key, key.replace("_", " ").capitalize())
            facts.append((prefix + label, money(value) if key.endswith(("amount", "subtotal", "price")) else str(value)))
    return facts, lines


@router.get("/approvals/{request_id}")
def request_detail(request_id: int, request: Request, actor: Actor = Depends(signed_in_person),
                   session: Session = Depends(database_work)):
    item = change_requests.get_request(session, actor, request_id)
    proposed_facts, proposed_lines = describe_values(item["proposed_values"])
    previous_facts, _ = describe_values(item["previous_values"])
    checks = item["proposed_values"].get("check_results") or []
    if item["request_type"] == "record_invoice" and item["status"] == "pending":  # as they stand right now
        try:
            facts = InvoiceFacts.from_values(item["proposed_values"]["invoice"], change_request_id=item["request_id"])
            checks = [check.to_dict() for check in run_invoice_checks(session, facts)]
        except BusinessRuleError:
            pass
    row = request_row(actor, item)
    events = audit_log.search_events(session, actor, text=item["target_reference"], limit=20)["results"] \
        if item["target_reference"] else []
    return render(request, actor, "request_detail.html", page_title=f"Request #{item['request_id']}",
                  page_subtitle=item["summary"], item=item, row=row, proposed_facts=proposed_facts,
                  proposed_lines=proposed_lines, previous_facts=previous_facts, checks=checks,
                  may_decide=any("post" in action for action in row["_actions"]),
                  events=[event for event in events if (event["details"] or {}).get("request_id") == item["request_id"]
                          or event["event_type"] in ("change_requested", "request_decided")])


@router.post("/approvals/{request_id}/decide")
async def decide(request_id: int, request: Request, actor: Actor = Depends(signed_in_person)):
    form = await submitted_form(request)
    approve = form.get("decision", "approve") == "approve"
    try:
        with database_session() as session:
            decided = change_requests.decide_request(session, actor, request_id, approve, str(form.get("note", "")))
            summary = decided.result_summary
        flash(request, f"Request #{request_id} {'approved' if approve else 'rejected'}. {summary}")
        return go_to(safe_return_address(str(form.get("return_to") or "/approvals")))
    except (NotAllowed, BusinessRuleError) as problem:
        flash(request, str(problem), "error")
        return go_to(f"/approvals/{request_id}")
