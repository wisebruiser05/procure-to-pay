"""agent_app - the Procure-to-Pay agent's one web page, http://localhost:8200.

  GET  /health                 for Docker's health check
  GET  /sign-in, POST /sign-in the person's usual username and password; the application gives this app a
                               60-minute agent key for them (kept here on the server, never in the browser)
  POST /sign-out               ends the key at once
  GET  /                       the page: a question box, an invoice file picker, one Submit button
  POST /runs                   starts a run; the answer or proposal appears below the form
  GET  /runs/{run_id}          the same page with that run (refreshes itself every 2 seconds while working)
  POST /runs/{run_id}/send     Send for approval: the only change the agent can ask for (a person decides)
  POST /runs/{run_id}/discard  drops the run

One page, FastAPI templates, plain CSS, no JavaScript. Every form carries a CSRF token. Every problem is
shown as a readable message on the page.
"""

import asyncio
import secrets
from decimal import Decimal
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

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
UPLOADER_ROLE = "Analyst"
STATUS_LABELS = {"ready_for_approval": "Ready for approval", "on_hold": "On hold", "duplicate": "Duplicate",
                 "exception": "Exception"}
FORM_EXPIRED = "This form has expired. Please reload the page and try again."
SIGN_IN_ENDED = "Your agent sign-in has ended (it lasts 60 minutes). Please sign in again."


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
                       session_cookie="agent_session", same_site="strict", max_age=60 * 60)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    app.state.signed_in = {}  # session id -> {agent_key, expires_at, person, runs}

    # ----------------------------------------------------------------------------- helpers

    def csrf_token(request: Request) -> str:
        if "csrf" not in request.session:
            request.session["csrf"] = secrets.token_urlsafe(24)
        return request.session["csrf"]

    def csrf_ok(request: Request, sent: str | None) -> bool:
        return bool(sent) and secrets.compare_digest(sent, request.session.get("csrf", ""))

    def signed_in_person(request: Request) -> dict | None:
        person = app.state.signed_in.get(request.session.get("sid", ""))
        if person and datetime.fromisoformat(person["expires_at"]) <= datetime.now(UTC):
            app.state.signed_in.pop(request.session.pop("sid"), None)
            request.session["message"] = SIGN_IN_ENDED
            return None
        return person

    def page(request: Request, person: dict, *, record: RunRecord | None = None, message: str | None = None,
             note: str | None = None, status_code: int = 200) -> HTMLResponse:
        return templates.TemplateResponse(request, "page.html", {
            "person": person, "may_upload": person["person"]["role"] == UPLOADER_ROLE, "record": record,
            "message": message, "note": note, "csrf": csrf_token(request), "labels": STATUS_LABELS,
            "approvals_url": settings.application_public_url + "/approvals", "longest": LONGEST_QUESTION},
            status_code=status_code)

    def sign_in_page(request: Request, message: str | None = None, note: str | None = None,
                     status_code: int = 200) -> HTMLResponse:
        return templates.TemplateResponse(request, "sign_in.html", {
            "csrf": csrf_token(request), "message": message or request.session.pop("message", None), "note": note},
            status_code=status_code)

    def refused(request: Request) -> HTMLResponse:
        return HTMLResponse(f"<p>{FORM_EXPIRED}</p><p><a href='/'>Back to the page</a></p>", status_code=403)

    def run_of(person: dict, run_id: str) -> RunRecord | None:
        return person["runs"].get(run_id)

    def no_run(request: Request, person: dict) -> HTMLResponse:
        return page(request, person, message="This run is no longer available. Start a new one above.", status_code=404)

    # ----------------------------------------------------------------------------- routes

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/sign-in", response_class=HTMLResponse)
    def sign_in_form(request: Request):
        if signed_in_person(request):
            return RedirectResponse("/", status_code=303)
        return sign_in_page(request)

    @app.post("/sign-in", response_class=HTMLResponse)
    async def sign_in(request: Request, username: str = Form(""), password: str = Form(""), csrf: str = Form("")):
        if not csrf_ok(request, csrf):
            return refused(request)
        if not username.strip() or not password:
            return sign_in_page(request, "Type your username and password.", status_code=400)
        try:
            async with connections.application(settings) as application:
                answer = await application.post("/api/v1/agent-keys", json={"username": username.strip(),
                                                                            "password": password})
        except httpx.HTTPError:
            return sign_in_page(request, f"Could not reach the Procure-to-Pay application at "
                                         f"{settings.application_url}. Check that 'docker compose up' is running.",
                                status_code=503)
        if answer.status_code != 201:
            said = (answer.json() if answer.headers.get("content-type", "").startswith("application/json") else {}).get("error", "")
            message = {401: "Wrong username or password.",
                       403: f"{said} The agent app is for people who do business work; the Admin role manages "
                            "users only."}.get(answer.status_code, said or "Sign-in did not work. Please try again.")
            return sign_in_page(request, message.strip(), status_code=answer.status_code)
        given = answer.json()
        sid = secrets.token_urlsafe(24)
        app.state.signed_in[sid] = {"agent_key": given["api_key"], "expires_at": given["expires_at"],
                                    "person": given["person"], "runs": {}}
        request.session["sid"] = sid
        return RedirectResponse("/", status_code=303)

    @app.post("/sign-out", response_class=HTMLResponse)
    async def sign_out(request: Request, csrf: str = Form("")):
        if not csrf_ok(request, csrf):
            return refused(request)
        person = app.state.signed_in.pop(request.session.pop("sid", ""), None)
        if person:
            try:
                async with connections.application(settings) as application:
                    await application.post("/api/v1/agent-keys/end",
                                           headers={"Authorization": f"Bearer {person['agent_key']}"})
            except httpx.HTTPError:
                pass  # the key ends by itself within 60 minutes anyway
        return sign_in_page(request, note="Signed out. Your agent sign-in has ended.")

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, note: str | None = None):
        person = signed_in_person(request)
        if not person:
            return RedirectResponse("/sign-in", status_code=303)
        return page(request, person, note="Discarded. Nothing was sent." if note == "discarded" else None)

    @app.post("/runs", response_class=HTMLResponse)
    async def start_run(request: Request, question: str = Form(""), invoice: UploadFile | None = File(None),
                        csrf: str = Form("")):
        person = signed_in_person(request)
        if not person:
            return RedirectResponse("/sign-in", status_code=303)
        if not csrf_ok(request, csrf):
            return refused(request)
        content = await invoice.read() if invoice and invoice.filename else b""
        question = question.strip()
        if not question and not content and not (invoice and invoice.filename):
            return page(request, person, message=NOTHING_TO_DO, status_code=400)
        if question and invoice and invoice.filename:
            return page(request, person, message="Ask a question or upload an invoice: one at a time, please.",
                        status_code=400)
        if invoice and invoice.filename and person["person"]["role"] != UPLOADER_ROLE:
            return page(request, person, message="Only Analysts can upload invoices. You can ask questions.",
                        status_code=403)
        run_id = new_run_id()
        recorder = connections.recorder(settings, person["agent_key"], run_id)
        if question:
            record, start = RunRecord(run_id, "question", question, recorder), {"question": question}
        else:
            record = RunRecord(run_id, "invoice", invoice.filename, recorder)
            start = {"file_name": invoice.filename, "file_content": content}
        person["runs"][run_id] = record
        record.task = asyncio.create_task(execute(settings, connections, person["agent_key"], record, start))
        await asyncio.wait({record.task}, timeout=connections.first_wait_seconds)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def show_run(request: Request, run_id: str):
        person = signed_in_person(request)
        if not person:
            return RedirectResponse("/sign-in", status_code=303)
        record = run_of(person, run_id)
        return page(request, person, record=record) if record else no_run(request, person)

    @app.post("/runs/{run_id}/send", response_class=HTMLResponse)
    async def send(request: Request, run_id: str, csrf: str = Form("")):
        person = signed_in_person(request)
        if not person:
            return RedirectResponse("/sign-in", status_code=303)
        if not csrf_ok(request, csrf):
            return refused(request)
        record = run_of(person, run_id)
        if not record:
            return no_run(request, person)
        if record.done and not record.sent and person["person"]["role"] == UPLOADER_ROLE:
            company = connections.company(settings, person["agent_key"], run_id, RunBudget(settings.limits))
            try:
                record.sent = await send_for_approval(company, record.state)
                record.send_problem = None
            except AgentProblem as problem:
                record.send_problem = str(problem)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.post("/runs/{run_id}/discard", response_class=HTMLResponse)
    def discard(request: Request, run_id: str, csrf: str = Form("")):
        person = signed_in_person(request)
        if not person:
            return RedirectResponse("/sign-in", status_code=303)
        if not csrf_ok(request, csrf):
            return refused(request)
        record = person["runs"].pop(run_id, None)
        if record and record.task and not record.task.done():
            record.task.cancel()
        return RedirectResponse("/?note=discarded", status_code=303)

    return app
