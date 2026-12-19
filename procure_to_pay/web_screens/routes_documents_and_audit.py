"""routes_documents_and_audit.py - the company's policies and contracts (search, read, open the PDF),
and the audit log: every look-up, request, decision and refusal, with personal data masked.
"""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from procure_to_pay.audit import audit_log
from procure_to_pay.documents import document_search
from procure_to_pay.rest_api.api_authentication import database_work
from procure_to_pay.services import dashboard_figures
from procure_to_pay.services.access_control import Actor
from procure_to_pay.services.errors import BusinessRuleError
from procure_to_pay.settings import start_of_today
from procure_to_pay.web_screens.page_rendering import (
    Column,
    ListPage,
    Tile,
    all_pages,
    chosen_tile,
    csv_download,
    page_numbers,
    render,
    show_list,
    wants_csv,
)
from procure_to_pay.web_screens.signed_in_person import signed_in_person

router = APIRouter(include_in_schema=False)


@router.get("/documents")
def documents(request: Request, actor: Actor = Depends(signed_in_person), session: Session = Depends(database_work)):
    question = (request.query_params.get("question") or "").strip()
    file_name = request.query_params.get("file_name") or None
    hits, problem = [], None
    if "question" in request.query_params:
        try:
            hits = document_search.search_documents(session, actor, question, file_name, limit=6)
        except BusinessRuleError as error:
            problem = str(error)
    listed = document_search.list_documents(session, actor)
    return render(request, actor, "documents.html", page_title="Documents",
                  page_subtitle="Company policies and supplier contracts. Every answer is cited to its rule or clause.",
                  question=question, file_name=file_name, hits=hits, problem=problem, searched="question" in request.query_params,
                  policies=[item for item in listed if item["document_type"] == "policy"],
                  contracts=[item for item in listed if item["document_type"] == "contract"])


@router.get("/documents/{file_name}/sections/{section_id}")
def document_section(file_name: str, section_id: str, request: Request, actor: Actor = Depends(signed_in_person),
                     session: Session = Depends(database_work)):
    section = document_search.get_document_section(session, actor, file_name, section_id)
    return render(request, actor, "document_section.html", page_title=section["citation"],
                  page_subtitle=section["document_title"], section=section)


@router.get("/documents/{file_name}/file")
def document_file(file_name: str, actor: Actor = Depends(signed_in_person), session: Session = Depends(database_work)):
    path = document_search.document_file_path(session, actor, file_name)
    return FileResponse(path, media_type="application/pdf", filename=path.name, content_disposition_type="inline")


AUDIT_COLUMNS = [
    Column("When", "occurred_at", "date"),
    Column("Who", "actor_employee_code", sub="actor_role"),
    Column("Channel", "channel", sub="agent_text"),
    Column("Event", "event_type"),
    Column("Action", "action", sub="target_reference"),
    Column("Outcome", "outcome", "status"),
    Column("Details (masked)", "details_text", "small"),
]
AUDIT_TILE_FILTERS = {"today": {}, "approvals": {"event_type": "request_decided,invoice_approved,invoice_rejected"},
                      "refusals": {"outcome": "refused"}, "mcp_calls": {"channel": "mcp"},
                      "agent_calls": {"channel": "agent"}, "all": {}}


def details_text(details: dict) -> str:
    text = "; ".join(f"{key}: {value}" for key, value in (details or {}).items() if value not in (None, "", {}, []))
    return text if len(text) <= 160 else text[:157] + "…"


@router.get("/audit-log")
def audit_page(request: Request, actor: Actor = Depends(signed_in_person), session: Session = Depends(database_work)):
    figures = dashboard_figures.audit_figures(session, actor)
    tiles = [Tile("today", "Today", figures["today"], "events since midnight"),
             Tile("approvals", "Decisions", figures["approvals"], "approved or rejected", "blue"),
             Tile("refusals", "Refusals", figures["refusals"], "role or rule said no", "red"),
             Tile("mcp_calls", "MCP calls", figures["mcp_calls"], "Claude Code, VS Code …", "amber"),
             Tile("agent_calls", "AI agent calls", figures["agent_calls"], "the AP agents", "amber"),
             Tile("all", "Everything", figures["all"], "", "grey")]
    chosen = chosen_tile(request, tiles, "today")
    filters = dict(AUDIT_TILE_FILTERS[chosen])
    if chosen == "today":
        filters["since"] = start_of_today()
    for name in ("text", "run_id", "channel"):
        if request.query_params.get(name):
            filters[name] = request.query_params[name]

    def fetch(limit, offset, **chosen_filters):
        found = audit_log.search_events(session, actor, limit=limit, offset=offset, **chosen_filters)
        for event in found["results"]:
            event["details_text"] = details_text(event["details"])
            event["agent_text"] = " · ".join(part for part in (event["agent_name"], event["run_id"] and
                                                                f"run {event['run_id']}") if part)
        return found

    if wants_csv(request):
        return csv_download("audit-log", AUDIT_COLUMNS, all_pages(fetch, **filters))
    limit, offset = page_numbers(request)
    found = fetch(limit, offset, **filters)
    listing = ListPage("Audit log", "Written as it happens and never changed or deleted. Names, phones, e-mails and "
                       "account numbers are masked.", AUDIT_COLUMNS, found["results"], found["total"], found["limit"],
                       offset, tiles, chosen, "Search action, record or employee code (e.g. EMP-104)…",
                       filters=[{"name": "channel", "label": "Channel",
                                 "options": [("screen", "Screen"), ("api", "API"), ("mcp", "MCP"), ("agent", "Agent")]}])
    return show_list(request, actor, listing)
