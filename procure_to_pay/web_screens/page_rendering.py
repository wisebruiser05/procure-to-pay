"""page_rendering.py - turning templates into pages, and the small helpers every page shares.

  render()            a page with the sidebar, the signed-in person, flash messages and form token
  flash()             a one-time message shown at the top of the next page ("Request #12 sent")
  go_to()             redirect after a form, so reloading the page never submits it twice
  Tile, tiles_bar     the KPI tiles that open every main page and filter it when clicked
  ListPage            search + filters + pages of 50 + CSV export of what is shown
"""

import csv
import io
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlencode

from fastapi import Request
from fastapi.responses import RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates

from procure_to_pay.formatting import format_date, format_datetime, format_inr, format_quantity
from procure_to_pay.services import change_requests
from procure_to_pay.services.access_control import PERMISSIONS, Actor, Permission, can
from procure_to_pay.services.errors import BusinessRuleError, NotAllowed
from procure_to_pay.settings import get_settings, today
from procure_to_pay.web_screens.signed_in_person import csrf_token

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

STATUS_TONES = {  # which colour a status chip gets
    "ready_for_approval": "ready", "approved": "approved", "paid": "approved", "on_hold": "hold",
    "exception": "exception", "duplicate": "muted", "rejected": "exception", "pending": "hold", "applied": "ready",
    "active": "ready", "blocked": "exception", "open": "ready", "open_awaiting": "ready",
    "partially_received": "hold", "closed": "approved", "cancelled": "muted", "success": "ready",
    "refused": "exception", "error": "hold",
}
REQUEST_TYPE_LABELS = {
    "create_supplier": "New supplier", "update_supplier": "Supplier change",
    "change_supplier_bank_account": "Bank change", "create_purchase_order": "New PO",
    "cancel_purchase_order": "Cancel PO", "close_purchase_order": "Close PO",
    "record_goods_receipt": "Goods receipt", "record_invoice": "Record invoice",
    "update_invoice_status": "Invoice status",
}


def money(value) -> str:
    if value in (None, ""):
        return "—"
    try:
        return format_inr(Decimal(str(value)))
    except (InvalidOperation, ValueError):
        return str(value)


def as_date(value) -> str:
    if not value:
        return "—"
    if isinstance(value, str):
        value = datetime.fromisoformat(value) if "T" in value else date.fromisoformat(value)
    return format_datetime(value) if isinstance(value, datetime) else format_date(value)


def quantity(value) -> str:
    return "—" if value in (None, "") else format_quantity(Decimal(str(value)))


def status_label(value) -> str:
    return REQUEST_TYPE_LABELS.get(str(value)) or str(value or "").replace("_", " ").capitalize()


def initials(name: str) -> str:
    return "".join(part[0] for part in (name or "?").split()[:2]).upper()


def age(value) -> str:
    if not value:
        return ""
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    days = (today() - (value.date() if isinstance(value, datetime) else value)).days
    return "today" if days <= 0 else f"{days}d"


templates.env.filters.update(money=money, as_date=as_date, quantity=quantity, label=status_label, initials=initials,
                             age=age, tone=lambda status: STATUS_TONES.get(str(status), "muted"))


def navigation(actor: Actor) -> list[tuple[str, str, str]]:
    """The sidebar: (address, label, icon) for the pages this role uses."""
    allowed = PERMISSIONS[actor.role]
    pages = [("/", "Dashboard", "▦")]
    if Permission.VIEW_RECORDS in allowed:
        pages += [("/approvals", "Approvals", "✓"), ("/invoices", "Invoices", "₹"), ("/suppliers", "Suppliers", "⌂"),
                  ("/purchase-orders", "Purchase orders", "▤"), ("/goods-receipts", "Goods receipts", "⇩"),
                  ("/documents", "Documents", "❏")]
    pages.append(("/audit-log", "Audit log", "☰"))
    if Permission.MANAGE_USERS_AND_KEYS in allowed:
        pages.append(("/admin/users", "Users & API keys", "⚿"))
    return pages


def flash(request: Request, message: str, tone: str = "success") -> None:
    request.session.setdefault("flash", []).append([tone, message])


def go_to(address: str) -> RedirectResponse:
    return RedirectResponse(address, status_code=303)


def render(request: Request, actor: Actor | None, template: str, status_code: int = 200, **context):
    waiting = context.pop("waiting_for_me", None)
    if waiting is None and actor is not None and can(actor, Permission.VIEW_RECORDS):
        waiting = waiting_count(actor)
    return templates.TemplateResponse(request, template, status_code=status_code, context={
        "me": actor, "navigation": navigation(actor) if actor else [], "waiting_for_me": waiting or 0,
        "flashes": request.session.pop("flash", []), "csrf_token": csrf_token(request),
        "today": today(), "company_name": get_settings().company_name, "path": request.url.path, **context})


def waiting_count(actor: Actor) -> int:
    from procure_to_pay.database.connection import database_session
    from procure_to_pay.services.dashboard_figures import invoices_waiting_for_payment_approval, request_figures

    with database_session() as session:
        return request_figures(session, actor)["waiting_for_me"] + len(invoices_waiting_for_payment_approval(session, actor))


# ------------------------------------------------------------------------------------- KPI tiles

@dataclass
class Tile:
    key: str
    label: str
    count: int
    detail: str = ""
    tone: str = "teal"  # teal, amber, blue, red, grey


def chosen_tile(request: Request, tiles: list[Tile], default: str) -> str:
    wanted = request.query_params.get("kpi") or default
    return wanted if wanted in {tile.key for tile in tiles} else default


# ------------------------------------------------------------------------------------- lists

@dataclass
class Column:
    heading: str
    key: str
    kind: str = "text"  # text, small, money, date, status, citations, actions
    link: str | None = None  # e.g. "/invoices/{invoice_id}"
    sub: str | None = None  # a second, smaller line under the value


@dataclass
class ListPage:
    title: str
    subtitle: str
    columns: list[Column]
    results: list[dict]
    total: int
    limit: int
    offset: int
    tiles: list[Tile] = field(default_factory=list)
    chosen: str = ""
    search_placeholder: str = "Search…"
    filters: list[dict] = field(default_factory=list)  # {"name", "label", "options": [(value, label)]}
    actions: list[tuple[str, str]] = field(default_factory=list)  # buttons: (address, label)
    empty_message: str = "Nothing matches. Try another tile or clear the search."


def page_address(request: Request, **changes) -> str:
    query = {key: value for key, value in request.query_params.items() if key not in changes and key != "export"}
    query.update({key: value for key, value in changes.items() if value not in (None, "")})
    return f"{request.url.path}?{urlencode(query)}" if query else request.url.path


def wants_csv(request: Request) -> bool:
    return request.query_params.get("export") == "csv"


def csv_download(file_stem: str, columns: list[Column], rows: list[dict]) -> StreamingResponse:
    """What the list shows (current tile, search and filters), every page of it, as a spreadsheet file."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([column.heading for column in columns])
    for row in rows:
        writer.writerow([_plain_cell(row.get(column.key)) for column in columns])
    name = f"{file_stem}-{today().isoformat()}.csv"
    return StreamingResponse(iter(["﻿" + buffer.getvalue()]), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


def _plain_cell(value) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@") else text  # never let a cell run as a formula


def all_pages(fetch, **filters) -> list[dict]:
    """Every result of a paged search (for CSV export), 50 at a time."""
    rows, offset = [], 0
    while True:
        found = fetch(limit=50, offset=offset, **filters)
        rows += found["results"]
        offset += found["limit"]
        if offset >= found["total"] or not found["results"]:
            return rows


def page_numbers(request: Request) -> tuple[int, int]:
    try:
        offset = max(0, int(request.query_params.get("offset", 0)))
    except ValueError:
        offset = 0
    return 25, offset


def pending_request_columns(what_heading: str) -> list[Column]:
    """The columns of a "pending approval" tile: requests for records that do not exist yet."""
    return [Column("Request", "request_id", link="/approvals/{request_id}"), Column(what_heading, "summary", sub="reason"),
            Column("Asked by", "requested_by"), Column("Asked", "requested_at", "date"), Column("Status", "status", "status")]


def send_request(request: Request, actor: Actor, session, request_type: str, values: dict, reason: str):
    """Submit a change request from a form: (the request, None), or (None, the problem to show on the form)."""
    try:
        made = change_requests.submit_request(session, actor, request_type, values, reason)
        session.commit()
    except (BusinessRuleError, NotAllowed) as problem:
        session.rollback()
        return None, str(problem)
    flash(request, f"Request #{made.id} sent: {made.summary}. A Manager will decide on it.")
    return made, None


def show_list(request: Request, actor: Actor, listing: ListPage, template: str = "list_page.html", **extra):
    """A list page: tiles, search, table, page links and the CSV link, all keeping the current choices."""
    return render(request, actor, template, listing=listing,
                  tile_address=lambda key: page_address(request, kpi=key, offset=None),
                  export_address=page_address(request, export="csv"),
                  previous_address=page_address(request, offset=max(0, listing.offset - listing.limit)),
                  next_address=page_address(request, offset=listing.offset + listing.limit), **extra)


def sliced(rows: list[dict], offset: int, limit: int) -> dict:
    """One page of an already complete list (for tiles computed in Python)."""
    return {"total": len(rows), "results": rows[offset:offset + limit]}
