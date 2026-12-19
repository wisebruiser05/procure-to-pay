"""agent_app - the Procure-to-Pay agent page, http://localhost:8200: the only screen people use.

  GET  /health                       for Docker's health check
  POST /acting-as                    choose who you are acting as (Procurement, Analyst or Manager): the
                                     role decides what the agents and the page may do for you
  GET  /                             Ask & upload: a question box, an invoice file picker (Analysts), Submit
  POST /runs                         starts a run; the answer or proposal appears below the form
  GET  /runs/{run_id}                the same view with that run (refreshes itself every 2 s while working)
  POST /runs/{run_id}/send           Send for approval: the only change the agent can ask for
  POST /runs/{run_id}/discard        drops the run
  GET  /approvals                    the requests waiting for the Manager, and the latest decisions
  POST /approvals/{id}/approve       the Manager approves (the application checks again, then makes the change)
  POST /approvals/{id}/reject        the Manager rejects, with a reason
  GET  /audit-log                    the audit log, 50 lines a page, filter by run id (personal data masked)

The page reaches the application with its own key (PROCURE_TO_PAY_PAGE_KEY) and the agents reach the MCP
server with the MCP key; both keys stay on the server, never in the browser. FastAPI templates, plain
CSS, no JavaScript. Every form carries a CSRF token. Every problem is shown as a readable message.
"""

import asyncio
import secrets
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

import httpx
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from procure_to_pay_agent.agent_app.connections import Connections
from procure_to_pay_agent.agent_app.runs import RunRecord, execute, new_run_id
from procure_to_pay_agent.agents.question_agent import LONGEST_QUESTION
from procure_to_pay_agent.agents.supervisor import send_for_approval
from procure_to_pay_agent.harness.run_limits import RunBudget
from procure_to_pay_agent.problems import AgentProblem
from procure_to_pay_agent.run_graph import NOTHING_TO_DO
from procure_to_pay_agent.settings import AgentSettings

HERE = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=HERE / "templates")


def rupees(amount) -> str:
    """₹5,40,891.94: Indian grouping (the last three digits, then pairs), always two decimals."""
    if amount is None:
        return ""
    whole, paise = f"{Decimal(str(amount)):.2f}".split(".")
    head, last_three = whole[:-3], whole[-3:]
    pairs = [head[max(0, end - 2):end] for end in range(len(head), 0, -2)][::-1]
    return "₹" + ",".join([*pairs, last_three]) + "." + paise


templates.env.filters["rupees"] = rupees
UPLOADER_ROLE, DECIDER_ROLE = "Analyst", "Manager"
STATUS_LABELS = {"ready_for_approval": "Ready for approval", "on_hold": "On hold", "duplicate": "Duplicate",
                 "exception": "Exception"}
FORM_EXPIRED = "This form has expired. Please reload the page and try again."
CHOOSE_FIRST = "Choose who you are acting as first (top right)."
AUDIT_PAGE_SIZE = 50
LIST_PEOPLE_AS = "EMP-104"  # any real person: the list of people is the same for everyone


class ApplicationProblem(Exception):
    """The application could not be reached, or said no; the message is a readable sentence."""


def create_agent_app(settings: AgentSettings | None = None, connections: Connections | None = None) -> FastAPI:
    settings = settings or AgentSettings.from_environment()
    connections = connections or Connections()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if connections.lifespan:
            async with connections.lifespan():
                yield
        else:
            yield

    app = FastAPI(title="Procure-to-Pay agent", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SessionMiddleware, secret_key=settings.session_secret_key or secrets.token_urlsafe(32),
                       session_cookie="agent_session", same_site="strict", max_age=8 * 60 * 60)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    app.state.runs = {}  # session id -> {run id -> RunRecord}

    # ----------------------------------------------------------------------------- the application

    async def application_call(acting_as: str, method: str, path: str, **options) -> dict:
        """One call to the application with the page key; a problem becomes a readable sentence."""
        try:
            async with connections.application(settings, acting_as) as application:
                answer = await application.request(method, f"/api/v1{path}", **options)
        except httpx.HTTPError:
            raise ApplicationProblem(f"Could not reach the Procure-to-Pay application at {settings.application_url}. "
                                     "Check that 'docker compose up' is running.") from None
        try:
            content = answer.json()
        except ValueError:
            content = {}
        if answer.status_code >= 400:
            raise ApplicationProblem(content.get("error") or f"The application answered {answer.status_code}.")
        return content

    async def everyone() -> list[dict]:
        return (await application_call(LIST_PEOPLE_AS, "GET", "/people"))["people"]

    # ----------------------------------------------------------------------------- helpers

    def csrf_token(request: Request) -> str:
        if "csrf" not in request.session:
            request.session["csrf"] = secrets.token_urlsafe(24)
        return request.session["csrf"]

    def csrf_ok(request: Request, sent: str | None) -> bool:
        return bool(sent) and secrets.compare_digest(sent, request.session.get("csrf", ""))

    def acting(request: Request) -> dict | None:
        """The person chosen in "Acting as": {employee_code, full_name, role, job_title}, or None."""
        return request.session.get("person")

    def my_runs(request: Request) -> dict:
        if "sid" not in request.session:
            request.session["sid"] = secrets.token_urlsafe(24)
        return app.state.runs.setdefault(request.session["sid"], {})

    async def render(request: Request, template: str, view: str, *, message: str | None = None,
                     note: str | None = None, status_code: int = 200, **context) -> HTMLResponse:
        person, people, waiting = acting(request), [], None
        message = message or request.session.pop("problem", None)
        note = note or request.session.pop("note", None)
        try:
            people = await everyone()
            if person:
                waiting = (await application_call(person["employee_code"], "GET", "/requests",
                                                  params={"status": "pending", "limit": 1}))["total"]
        except ApplicationProblem as problem:
            message = message or str(problem)
        return templates.TemplateResponse(request, template, {
            "person": person, "people": people, "view": view, "waiting": waiting, "csrf": csrf_token(request),
            "message": message, "note": note, "labels": STATUS_LABELS,
            "may_upload": bool(person) and person["role"] == UPLOADER_ROLE,
            "may_decide": bool(person) and person["role"] == DECIDER_ROLE, "longest": LONGEST_QUESTION,
            **context}, status_code=status_code)

    def ask_view(request: Request, **context):
        return render(request, "page.html", "ask", **context)

    def refused() -> HTMLResponse:
        return HTMLResponse(f"<p>{FORM_EXPIRED}</p><p><a href='/'>Back to the page</a></p>", status_code=403)

    async def no_run(request: Request) -> HTMLResponse:
        return await ask_view(request, message="This run is no longer available. Start a new one above.",
                              status_code=404)

    # ----------------------------------------------------------------------------- choosing who you are

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/acting-as", response_class=HTMLResponse)
    async def choose_person(request: Request, employee_code: str = Form(""), csrf: str = Form("")):
        if not csrf_ok(request, csrf):
            return refused()
        try:
            chosen = next((person for person in await everyone() if person["employee_code"] == employee_code), None)
        except ApplicationProblem as problem:
            return await ask_view(request, message=str(problem), status_code=503)
        if not chosen:
            return await ask_view(request, message="Choose one of the people in the list.", status_code=400)
        if (acting(request) or {}).get("employee_code") != chosen["employee_code"]:
            my_runs(request).clear()  # a run belongs to the person it was made for
        request.session["person"] = chosen
        request.session["note"] = f"You are now acting as {chosen['full_name']} ({chosen['role']})."
        return RedirectResponse("/", status_code=303)

    # ----------------------------------------------------------------------------- Ask & upload

    @app.get("/", response_class=HTMLResponse)
    async def home(request: Request, note: str | None = None):
        return await ask_view(request, note="Discarded. Nothing was sent." if note == "discarded" else None)

    @app.post("/runs", response_class=HTMLResponse)
    async def start_run(request: Request, question: str = Form(""), invoice: UploadFile | None = File(None),
                        csrf: str = Form("")):
        if not csrf_ok(request, csrf):
            return refused()
        person = acting(request)
        if not person:
            return await ask_view(request, message=CHOOSE_FIRST, status_code=400)
        content = await invoice.read() if invoice and invoice.filename else b""
        question = question.strip()
        if not question and not content and not (invoice and invoice.filename):
            return await ask_view(request, message=NOTHING_TO_DO, status_code=400)
        if question and invoice and invoice.filename:
            return await ask_view(request, message="Ask a question or upload an invoice: one at a time, please.",
                                  status_code=400)
        if invoice and invoice.filename and person["role"] != UPLOADER_ROLE:
            return await ask_view(request, message="Only Analysts upload invoices. You can ask questions.",
                                  status_code=403)
        run_id = new_run_id()
        recorder = connections.recorder(settings, person["employee_code"], run_id)
        if question:
            record, start = RunRecord(run_id, "question", question, recorder), {"question": question}
        else:
            record = RunRecord(run_id, "invoice", invoice.filename, recorder)
            start = {"file_name": invoice.filename, "file_content": content}
        my_runs(request)[run_id] = record
        record.task = asyncio.create_task(execute(settings, connections, person["employee_code"], record, start))
        await asyncio.wait({record.task}, timeout=connections.first_wait_seconds)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    async def show_run(request: Request, run_id: str):
        record = my_runs(request).get(run_id)
        return await ask_view(request, record=record) if record else await no_run(request)

    @app.post("/runs/{run_id}/send", response_class=HTMLResponse)
    async def send(request: Request, run_id: str, csrf: str = Form("")):
        if not csrf_ok(request, csrf):
            return refused()
        record, person = my_runs(request).get(run_id), acting(request)
        if not record:
            return await no_run(request)
        if record.done and not record.sent and person and person["role"] == UPLOADER_ROLE:
            company = connections.company(settings, person["employee_code"], run_id, RunBudget(settings.limits))
            try:
                record.sent = await send_for_approval(company, record.state)
                record.send_problem = None
            except AgentProblem as problem:
                record.send_problem = str(problem)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.post("/runs/{run_id}/discard", response_class=HTMLResponse)
    def discard(request: Request, run_id: str, csrf: str = Form("")):
        if not csrf_ok(request, csrf):
            return refused()
        record = my_runs(request).pop(run_id, None)
        if record and record.task and not record.task.done():
            record.task.cancel()
        return RedirectResponse("/?note=discarded", status_code=303)

    # ----------------------------------------------------------------------------- Approvals

    @app.get("/approvals", response_class=HTMLResponse)
    async def approvals(request: Request):
        person = acting(request)
        if not person:
            return await render(request, "approvals.html", "approvals", message=CHOOSE_FIRST, pending=[], decided=[])
        try:
            pending = (await application_call(person["employee_code"], "GET", "/requests",
                                              params={"status": "pending", "limit": 50}))["results"]
            decided = [item for item in (await application_call(person["employee_code"], "GET", "/requests",
                                                                params={"limit": 50}))["results"]
                       if item["status"] != "pending"][:10]
        except ApplicationProblem as problem:
            return await render(request, "approvals.html", "approvals", message=str(problem), pending=[], decided=[],
                                status_code=503)
        return await render(request, "approvals.html", "approvals", pending=pending, decided=decided)

    async def decide(request: Request, request_id: int, approve: bool, note: str, csrf: str):
        if not csrf_ok(request, csrf):
            return refused()
        person = acting(request)
        if not person:
            request.session["problem"] = CHOOSE_FIRST
            return RedirectResponse("/approvals", status_code=303)
        try:
            decided = await application_call(person["employee_code"], "POST",
                                             f"/requests/{request_id}/{'approve' if approve else 'reject'}",
                                             json={"note": note.strip()})
        except ApplicationProblem as problem:
            request.session["problem"] = f"Request #{request_id}: {problem}"
            return RedirectResponse(f"/approvals#request-{request_id}", status_code=303)
        request.session["note"] = (f"Request #{request_id} approved: {decided.get('result_summary')}" if approve
                                   else f"Request #{request_id} rejected. Nothing was changed.")
        return RedirectResponse("/approvals", status_code=303)

    @app.post("/approvals/{request_id}/approve", response_class=HTMLResponse)
    async def approve_request(request: Request, request_id: int, note: str = Form(""), csrf: str = Form("")):
        return await decide(request, request_id, True, note, csrf)

    @app.post("/approvals/{request_id}/reject", response_class=HTMLResponse)
    async def reject_request(request: Request, request_id: int, note: str = Form(""), csrf: str = Form("")):
        return await decide(request, request_id, False, note, csrf)

    # ----------------------------------------------------------------------------- Audit log

    @app.get("/audit-log", response_class=HTMLResponse)
    async def audit_log(request: Request, run_id: str = "", page: int = 1):
        person, page, run_id = acting(request), max(1, page), run_id.strip()[:64]

        def link(number: int) -> str:
            return "/audit-log?" + urlencode({"run_id": run_id, "page": number} if run_id else {"page": number})

        empty = {"events": [], "total": 0, "page": 1, "pages": 1, "run_id": run_id, "link": link}
        if not person:
            return await render(request, "audit_log.html", "audit", message=CHOOSE_FIRST, **empty)
        params = {"limit": AUDIT_PAGE_SIZE, "offset": (page - 1) * AUDIT_PAGE_SIZE} | ({"run_id": run_id} if run_id else {})
        try:
            found = await application_call(person["employee_code"], "GET", "/audit-events", params=params)
        except ApplicationProblem as problem:
            return await render(request, "audit_log.html", "audit", message=str(problem), status_code=503, **empty)
        return await render(request, "audit_log.html", "audit", events=found["results"], total=found["total"],
                            page=page, pages=max(1, -(-found["total"] // AUDIT_PAGE_SIZE)), run_id=run_id, link=link)

    return app
