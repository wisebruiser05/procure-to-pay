"""agent_app - the Procure-to-Pay agent page, http://localhost:8200: the only screen people use.

  GET  /health                       for Docker's health check
  GET  /login, POST /login           username + the demo password; POST /logout ends the session
  GET  /                             Dashboard: four figures for your role, recent cases, this month by supplier
  GET  /cases                        Invoice cases: search, status tabs, month, 25 a page
  GET  /cases/{case_key}             one case: the invoice, order, receipts, checks, decision and its history
  GET  /approvals                    what is waiting for the Manager, and the latest decisions
  POST /approvals/{id}/approve       the Manager approves (the application checks again, then makes the change)
  POST /approvals/{id}/reject        the Manager rejects, with a reason
  GET  /upload                       Analysts: upload a supplier invoice; the agents read and check it
  GET  /ask                          everyone: a new chat with the agent about invoices, orders or policy
  POST /ask/transcribe               a spoken question (the microphone on Ask) back as text, for the person to
                                     check and send; answers JSON. Whisper on Groq; the recording is not kept
  GET  /ask/chats/{chat_id}          one of your chats (saved, so still there after logging out); ?delete=1 asks first
  POST /ask/chats/{chat_id}/delete   deletes one of your chats
  POST /runs                         starts a run: a question (in a new chat, or a follow-up with chat_id) or an
                                     upload; GET /runs/{run_id} shows it (refreshes every 2 s while working)
  POST /runs/{run_id}/send           Send for approval: the only change the agent can ask for
  POST /runs/{run_id}/discard        drops the run
  GET  /purchasing                   Suppliers & orders: suppliers, purchase orders and goods receipts
  GET  /purchasing/suppliers/{id}, /purchasing/orders/{po_number}   one supplier, one order

People log in with their username and the one demo password (PROCURE_TO_PAY_DEMO_PASSWORD); the session
ends after 60 minutes without use. The page reaches the application with its own key (page key) and the
agents reach the MCP server with the MCP key; both keys stay on the server, never in the browser. FastAPI
templates, plain CSS, and no JavaScript except the microphone on Ask (static/speech.js: without it, the page
works as before). Every form carries a CSRF token. Every problem is a readable message.
"""

import asyncio
import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from procure_to_pay_agent.agent_app import formatting
from procure_to_pay_agent.agent_app.connections import Connections

from procure_to_pay_agent.agent_app.runs import SOMETHING_WENT_WRONG, RunRecord, execute, new_run_id
from procure_to_pay_agent.agents.question_agent import LONGEST_QUESTION
from procure_to_pay_agent.agents.supervisor import send_for_approval
from procure_to_pay_agent.harness.run_limits import RunBudget
from procure_to_pay_agent.problems import AgentProblem
from procure_to_pay_agent.run_graph import NOTHING_TO_DO
from procure_to_pay_agent.settings import AgentSettings
from procure_to_pay_agent.speech import MOST_AUDIO_BYTES, check_audio

HERE = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=HERE / "templates")
formatting.install(templates.env)
rupees = formatting.rupees  # ₹5,40,891.94, also used by the tests

UPLOADER_ROLE, DECIDER_ROLE = "Analyst", "Manager"
IDLE_LIMIT_SECONDS = 60 * 60
FORM_EXPIRED = "This form has expired. Please reload the page and try again."
SESSION_ENDED = "Your session ended after 60 minutes without use. Please log in again."
NOTHING_HEARD = "I couldn't hear a question in that recording. Please try again, closer to the microphone, or type it."
ONLY_ANALYSTS_UPLOAD = "Only Analysts upload invoices. You can ask questions."
CASE_TABS = [("", "All"), ("waiting", "Waiting"), ("on_hold", "On hold"), ("exception", "Exception"),
             ("duplicate", "Duplicate"), ("approved", "Approved"), ("rejected", "Rejected")]
CASES_PER_PAGE, ROWS_PER_PAGE = 25, 25
PURCHASING_TABS = [("suppliers", "Suppliers"), ("orders", "Purchase orders"), ("receipts", "Goods receipts")]


def clock() -> float:
    """Seconds now; the tests move it forward to check the 60-minute limit."""
    return time.time()


class ApplicationProblem(Exception):
    """The application could not be reached, or said no; the message is a readable sentence."""

    def __init__(self, message: str, status_code: int = 503):
        super().__init__(message)
        self.status_code = status_code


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
            message = content.get("error") if isinstance(content, dict) else None
            raise ApplicationProblem(message or f"The application answered {answer.status_code}.", answer.status_code)
        return content

    # ----------------------------------------------------------------------------- the session

    def csrf_token(request: Request) -> str:
        if "csrf" not in request.session:
            request.session["csrf"] = secrets.token_urlsafe(24)
        return request.session["csrf"]

    def csrf_ok(request: Request, sent: str | None) -> bool:
        return bool(sent) and secrets.compare_digest(sent, request.session.get("csrf", ""))

    def signed_in(request: Request) -> dict | None:
        """The person logged in: {employee_code, full_name, role, job_title}; None after 60 idle minutes."""
        person = request.session.get("person")
        if not person:
            return None
        now = clock()
        if now - request.session.get("last_seen", 0) > IDLE_LIMIT_SECONDS:
            forget(request)
            request.session["note"] = SESSION_ENDED
            return None
        request.session["last_seen"] = now
        return person

    def forget(request: Request) -> None:
        app.state.runs.pop(request.session.get("sid"), None)
        request.session.clear()

    def to_login() -> RedirectResponse:
        return RedirectResponse("/login", status_code=303)

    def my_runs(request: Request) -> dict:
        if "sid" not in request.session:
            request.session["sid"] = secrets.token_urlsafe(24)
        return app.state.runs.setdefault(request.session["sid"], {})

    async def render(request: Request, template: str, view: str, *, message: str | None = None,
                     note: str | None = None, status_code: int = 200, **context) -> HTMLResponse:
        person, waiting = request.session.get("person"), None
        message = message or request.session.pop("problem", None)
        note = note or request.session.pop("note", None)
        if person and person["role"] == DECIDER_ROLE:
            try:
                waiting = (await application_call(person["employee_code"], "GET", "/requests",
                                                  params={"waiting_for_me": True, "limit": 1}))["total"]
            except ApplicationProblem as problem:
                message = message or str(problem)
        return templates.TemplateResponse(request, template, {
            "person": person, "view": view, "waiting": waiting, "csrf": csrf_token(request), "message": message,
            "note": note, "may_upload": bool(person) and person["role"] == UPLOADER_ROLE,
            "may_decide": bool(person) and person["role"] == DECIDER_ROLE, "longest": LONGEST_QUESTION,
            **context}, status_code=status_code)

    def refused() -> HTMLResponse:
        return HTMLResponse(f"<p>{FORM_EXPIRED}</p><p><a href='/'>Back to the page</a></p>", status_code=403)

    async def problem_page(request: Request, problem: ApplicationProblem, view: str, title: str) -> HTMLResponse:
        return await render(request, "problem.html", view, message=str(problem), title=title,
                            status_code=problem.status_code if problem.status_code in (403, 404) else 503)

    # ----------------------------------------------------------------------------- logging in and out

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/login", response_class=HTMLResponse)
    async def login_form(request: Request):
        if signed_in(request):
            return RedirectResponse("/", status_code=303)
        return await render(request, "login.html", "login")

    @app.post("/login", response_class=HTMLResponse)
    async def log_in(request: Request, username: str = Form(""), password: str = Form(""), csrf: str = Form("")):
        if not csrf_ok(request, csrf):
            return refused()
        if not username.strip() or not password:
            return await render(request, "login.html", "login", message="Type your username and password.",
                                username=username, status_code=400)
        try:
            person = await application_call("", "POST", "/sign-in",
                                            json={"username": username.strip(), "password": password})
        except ApplicationProblem as problem:
            return await render(request, "login.html", "login", message=str(problem), username=username,
                                status_code=problem.status_code if problem.status_code in (401, 429) else 503)
        forget(request)  # a fresh session for the person: nothing carries over from before
        request.session.update(person=person, last_seen=clock(), csrf=secrets.token_urlsafe(24))
        return RedirectResponse("/", status_code=303)

    @app.post("/logout", response_class=HTMLResponse)
    def log_out(request: Request, csrf: str = Form("")):
        if not csrf_ok(request, csrf):
            return refused()
        forget(request)
        request.session["note"] = "You have logged out."
        return to_login()

    # ----------------------------------------------------------------------------- dashboard and cases

    @app.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request):
        if not (person := signed_in(request)):
            return to_login()
        try:
            figures = await application_call(person["employee_code"], "GET", "/dashboard")
        except ApplicationProblem as problem:
            return await problem_page(request, problem, "dashboard", "Dashboard")
        largest = max((float(row["total_amount"]) for row in figures["value_by_supplier"]), default=0) or 1
        return await render(request, "dashboard.html", "dashboard", figures=figures, largest=largest)

    @app.get("/cases", response_class=HTMLResponse)
    async def case_list(request: Request, text: str = "", status: str = "", month: str = "", page: int = 1):
        if not (person := signed_in(request)):
            return to_login()
        page = max(1, page)
        search = {key: value.strip() for key, value in {"text": text, "status": status, "month": month}.items()
                  if value.strip()}
        try:
            found = await application_call(person["employee_code"], "GET", "/cases",
                                           params={**search, "limit": CASES_PER_PAGE,
                                                   "offset": (page - 1) * CASES_PER_PAGE})
        except ApplicationProblem as problem:
            found, message = {"total": 0, "results": [], "counts": {}}, str(problem)
        else:
            message = None
        pages = max(1, -(-found["total"] // CASES_PER_PAGE))
        return await render(request, "cases.html", "cases", message=message, found=found, search=search,
                            tabs=CASE_TABS, page=page, pages=pages, all_count=sum(found["counts"].values()))

    @app.get("/cases/{case_key}", response_class=HTMLResponse)
    async def case_page(request: Request, case_key: str):
        if not (person := signed_in(request)):
            return to_login()
        try:
            case = await application_call(person["employee_code"], "GET", f"/cases/{case_key[:40]}")
        except ApplicationProblem as problem:
            return await problem_page(request, problem, "cases", "Invoice case")
        if case["case_key"] != case_key:  # an approved request now lives on its invoice's page
            return RedirectResponse(f"/cases/{case['case_key']}", status_code=303)
        return await render(request, "case.html", "cases", case=case, trail=case_trail(case),
                            decision=decision_words(case.get("pending_request")))

    # ----------------------------------------------------------------------------- approvals

    @app.get("/approvals", response_class=HTMLResponse)
    async def approvals(request: Request):
        if not (person := signed_in(request)):
            return to_login()
        try:
            pending = (await application_call(person["employee_code"], "GET", "/requests",
                                              params={"status": "pending", "limit": 50}))["results"]
            latest = (await application_call(person["employee_code"], "GET", "/requests", params={"limit": 50}))
        except ApplicationProblem as problem:
            return await problem_page(request, problem, "approvals", "Approvals")
        decided = sorted((item for item in latest["results"] if item["status"] != "pending"),
                         key=lambda item: item["decided_at"] or "", reverse=True)[:12]
        for item in pending + decided:
            item["case_link"] = case_link(item)
            item["decision"] = decision_words(item)
        return await render(request, "approvals.html", "approvals", pending=pending, decided=decided)

    async def decide(request: Request, request_id: int, approve: bool, note: str, csrf: str, back: str):
        if not (person := signed_in(request)):
            return to_login()
        if not csrf_ok(request, csrf):
            return refused()
        back = back if re.fullmatch(r"/cases/(invoice|request)-\d+", back or "") else "/approvals"
        try:
            decided = await application_call(person["employee_code"], "POST",
                                             f"/requests/{request_id}/{'approve' if approve else 'reject'}",
                                             json={"note": note.strip()})
        except ApplicationProblem as problem:
            request.session["problem"] = f"Request #{request_id}: {problem}"
            return RedirectResponse(back, status_code=303)
        request.session["note"] = (f"Request #{request_id} approved: {decided.get('result_summary')}" if approve
                                   else f"Request #{request_id} rejected. Nothing was changed.")
        return RedirectResponse(back, status_code=303)

    @app.post("/approvals/{request_id}/approve", response_class=HTMLResponse)
    async def approve_request(request: Request, request_id: int, note: str = Form(""), csrf: str = Form(""),
                              back: str = Form("")):
        return await decide(request, request_id, True, note, csrf, back)

    @app.post("/approvals/{request_id}/reject", response_class=HTMLResponse)
    async def reject_request(request: Request, request_id: int, note: str = Form(""), csrf: str = Form(""),
                             back: str = Form("")):
        return await decide(request, request_id, False, note, csrf, back)

    # ----------------------------------------------------------------------------- the agent: upload and ask

    def run_view(request: Request, record: RunRecord | None, **context):
        kind = record.kind if record else context.pop("kind", "question")
        if kind == "invoice":
            return render(request, "upload.html", "upload", record=record, **context)
        return chat_view(request, context.pop("chat_id", None), **context)

    # ----------------------------------------------------------------------------- the agent: chats (Ask)

    async def chat_view(request: Request, chat_id: int | None, *, confirm_delete: bool = False, question: str = "",
                        status_code: int = 200, message: str | None = None, **context) -> HTMLResponse:
        """The Ask page: your chats on the left, the open chat (or a new one) on the right."""
        code = request.session["person"]["employee_code"]
        chat = None
        try:
            chats = (await application_call(code, "GET", "/chats"))["results"]
            if chat_id:
                chat = await application_call(code, "GET", f"/chats/{chat_id}")
        except ApplicationProblem as problem:
            if problem.status_code == 404:
                return await problem_page(request, ApplicationProblem(
                    "This chat was not found. It may have been deleted.", 404), "ask", "Ask a question")
            chats, message = [], message or str(problem)
        working = next((run for run in my_runs(request).values()
                        if run.kind == "question" and chat and run.chat_id == chat["chat_id"] and not run.done), None)
        return await render(request, "ask.html", "ask", chats=chats, chat=chat, working=working, question=question,
                            confirm_delete=confirm_delete and bool(chat), message=message, status_code=status_code,
                            **context)

    def earlier_turns(chat: dict) -> list[dict]:
        """A chat's answered questions, for a follow-up: [{question, answer}] (failed answers are left out)."""
        turns, messages = [], chat["messages"]
        for asked, answered in zip(messages, messages[1:]):
            if asked["sender"] == "person" and answered["sender"] == "agent" and not answered["problem"]:
                turns.append({"question": asked["text"], "answer": answered["text"]})
        return turns

    def save_in_chat(acting_as: str):
        async def save(record: RunRecord) -> None:
            answer = record.state.get("answer")
            await application_call(acting_as, "POST", f"/chats/{record.chat_id}/messages", json={
                "sender": "agent", "text": answer or record.problem or SOMETHING_WENT_WRONG,
                "run_id": record.run_id, "problem": not answer})
        return save

    @app.get("/ask/chats/{chat_id}", response_class=HTMLResponse)
    async def chat_page(request: Request, chat_id: int, delete: str = ""):
        if not signed_in(request):
            return to_login()
        return await chat_view(request, chat_id, confirm_delete=bool(delete))

    @app.post("/ask/chats/{chat_id}/delete", response_class=HTMLResponse)
    async def delete_chat(request: Request, chat_id: int, csrf: str = Form("")):
        if not (person := signed_in(request)):
            return to_login()
        if not csrf_ok(request, csrf):
            return refused()
        try:
            await application_call(person["employee_code"], "DELETE", f"/chats/{chat_id}")
        except ApplicationProblem as problem:
            message = "This chat was not found. It may have been deleted." if problem.status_code == 404 else str(problem)
            return await problem_page(request, ApplicationProblem(message, problem.status_code), "ask", "Ask a question")
        request.session["note"] = "Chat deleted."
        return RedirectResponse("/ask", status_code=303)

    @app.get("/upload", response_class=HTMLResponse)
    async def upload_page(request: Request, note: str | None = None):
        if not signed_in(request):
            return to_login()
        return await run_view(request, None, kind="invoice",
                              note="Discarded. Nothing was sent." if note == "discarded" else None)

    @app.get("/ask", response_class=HTMLResponse)
    async def ask_page(request: Request, question: str = ""):
        if not signed_in(request):
            return to_login()
        return await chat_view(request, None, question=question[:LONGEST_QUESTION])

    @app.post("/ask/transcribe")
    async def transcribe(request: Request, audio: UploadFile | None = File(None), csrf: str = Form("")):
        """A spoken question back as text. Nothing is sent to the agent: the text goes into the question box."""
        if not (person := signed_in(request)):
            return JSONResponse({"error": "Please log in again, then record your question."}, status_code=401)
        if not csrf_ok(request, csrf):
            return JSONResponse({"error": FORM_EXPIRED}, status_code=403)
        recording = await audio.read(MOST_AUDIO_BYTES + 1) if audio else b""
        try:
            kind = check_audio(recording)
        except AgentProblem as problem:
            return JSONResponse({"error": str(problem)}, status_code=400)
        recorder = connections.recorder(settings, person["employee_code"], new_run_id())
        started = time.monotonic()
        try:
            text = " ".join((await connections.transcriber(settings)(recording, f"question.{kind}")).split())
        except AgentProblem as problem:
            await recorder.record("speech", "spoken question", "error", {"model": settings.speech_model,
                                                                      "problem": str(problem)[:200]})
            return JSONResponse({"error": str(problem)}, status_code=503)
        await recorder.record("speech", "spoken question written out", "success" if text else "error", {
            "model": settings.speech_model, "duration_ms": int((time.monotonic() - started) * 1000),
            "characters": len(text)})
        if not text:
            return JSONResponse({"error": NOTHING_HEARD}, status_code=422)
        return JSONResponse({"text": text[:LONGEST_QUESTION]})

    @app.post("/runs", response_class=HTMLResponse)
    async def start_run(request: Request, question: str = Form(""), invoice: UploadFile | None = File(None),
                        csrf: str = Form(""), chat_id: str = Form("")):
        if not (person := signed_in(request)):
            return to_login()
        if not csrf_ok(request, csrf):
            return refused()
        has_file = bool(invoice and invoice.filename)
        content = await invoice.read() if has_file else b""
        question = question.strip()
        kind = "invoice" if has_file else "question"
        chat_id = int(chat_id) if chat_id.strip().isdigit() else None
        if not question and not has_file:
            return await run_view(request, None, kind=kind, chat_id=chat_id, message=NOTHING_TO_DO, status_code=400)
        if question and has_file:
            return await run_view(request, None, kind=kind, status_code=400,
                                  message="Ask a question or upload an invoice: one at a time, please.")
        if has_file and person["role"] != UPLOADER_ROLE:
            return await run_view(request, None, kind=kind, message=ONLY_ANALYSTS_UPLOAD, status_code=403)
        run_id = new_run_id()
        recorder = connections.recorder(settings, person["employee_code"], run_id)
        code, when_done = person["employee_code"], None
        if question:
            try:  # the question goes into its chat first: a follow-up in an open chat, or a new chat
                chat = await application_call(code, "GET", f"/chats/{chat_id}") if chat_id else \
                    await application_call(code, "POST", "/chats", json={"title": question})
                await application_call(code, "POST", f"/chats/{chat['chat_id']}/messages",
                                       json={"sender": "person", "text": question})
            except ApplicationProblem as problem:
                if problem.status_code == 404:
                    return await problem_page(request, ApplicationProblem(
                        "This chat was not found. It may have been deleted.", 404), "ask", "Ask a question")
                return await run_view(request, None, kind=kind, message=str(problem), status_code=503)
            record, when_done = RunRecord(run_id, "question", question, recorder, chat_id=chat["chat_id"]), save_in_chat(code)
            start = {"question": question, "history": earlier_turns(chat) if chat.get("messages") else []}
        else:
            record = RunRecord(run_id, "invoice", invoice.filename, recorder)
            start = {"file_name": invoice.filename, "file_content": content}
        my_runs(request)[run_id] = record
        record.task = asyncio.create_task(execute(settings, connections, code, record, start, when_done))
        await asyncio.wait({record.task}, timeout=connections.first_wait_seconds)
        if record.chat_id:
            return RedirectResponse(f"/ask/chats/{record.chat_id}", status_code=303)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    async def no_run(request: Request) -> HTMLResponse:
        return await run_view(request, None, kind="question", status_code=404,
                              message="This run is no longer available. Start a new one.")

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    async def show_run(request: Request, run_id: str):
        if not signed_in(request):
            return to_login()
        record = my_runs(request).get(run_id)
        if record and record.chat_id:  # a question lives in its chat
            return RedirectResponse(f"/ask/chats/{record.chat_id}", status_code=303)
        return await run_view(request, record) if record else await no_run(request)

    @app.post("/runs/{run_id}/send", response_class=HTMLResponse)
    async def send(request: Request, run_id: str, csrf: str = Form("")):
        if not (person := signed_in(request)):
            return to_login()
        if not csrf_ok(request, csrf):
            return refused()
        record = my_runs(request).get(run_id)
        if not record:
            return await no_run(request)
        if record.done and not record.sent and person["role"] == UPLOADER_ROLE and record.state.get("proposal"):
            company = connections.company(settings, person["employee_code"], run_id, RunBudget(settings.limits))
            try:
                record.sent = await send_for_approval(company, record.state)
                record.send_problem = None
            except AgentProblem as problem:
                record.send_problem = str(problem)
        if record.sent:
            request.session["note"] = (f"Sent for approval as request #{record.sent['request_id']}. Only the Manager "
                                       "can approve it; the agent cannot approve anything.")
            return RedirectResponse(f"/cases/request-{record.sent['request_id']}", status_code=303)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.post("/runs/{run_id}/discard", response_class=HTMLResponse)
    def discard(request: Request, run_id: str, csrf: str = Form("")):
        if not signed_in(request):
            return to_login()
        if not csrf_ok(request, csrf):
            return refused()
        record = my_runs(request).pop(run_id, None)
        if record and record.task and not record.task.done():
            record.task.cancel()
        return RedirectResponse("/upload?note=discarded", status_code=303)

    # ----------------------------------------------------------------------------- suppliers and orders

    @app.get("/purchasing", response_class=HTMLResponse)
    async def purchasing(request: Request, tab: str = "suppliers", text: str = "", status: str = "", page: int = 1):
        if not (person := signed_in(request)):
            return to_login()
        tab = tab if tab in dict(PURCHASING_TABS) else "suppliers"
        page, path = max(1, page), {"suppliers": "/suppliers", "orders": "/purchase-orders",
                                    "receipts": "/goods-receipts"}[tab]
        params = {"limit": ROWS_PER_PAGE, "offset": (page - 1) * ROWS_PER_PAGE}
        if text.strip():
            params["po_number" if tab == "receipts" else "text"] = text.strip()
        if status.strip() and tab != "receipts":
            params["status"] = status.strip()
        try:
            found = await application_call(person["employee_code"], "GET", path, params=params)
        except ApplicationProblem as problem:
            found, message = {"total": 0, "results": []}, str(problem)
        else:
            message = None
        return await render(request, "purchasing.html", "purchasing", message=message, tab=tab, tabs=PURCHASING_TABS,
                            found=found, text=text.strip(), status=status.strip(), page=page,
                            pages=max(1, -(-found["total"] // ROWS_PER_PAGE)))

    @app.get("/purchasing/suppliers/{supplier_id}", response_class=HTMLResponse)
    async def supplier_page(request: Request, supplier_id: str):
        if not (person := signed_in(request)):
            return to_login()
        try:
            supplier = await application_call(person["employee_code"], "GET", f"/suppliers/{supplier_id[:20]}")
            orders = await application_call(person["employee_code"], "GET", "/purchase-orders",
                                            params={"supplier_id": supplier["supplier_id"], "limit": 12})
            cases = await application_call(person["employee_code"], "GET", "/cases",
                                           params={"supplier_id": supplier["supplier_id"], "limit": 10})
        except ApplicationProblem as problem:
            return await problem_page(request, problem, "purchasing", "Supplier")
        return await render(request, "supplier.html", "purchasing", supplier=supplier, orders=orders, cases=cases)

    @app.get("/purchasing/orders/{po_number}", response_class=HTMLResponse)
    async def order_page(request: Request, po_number: str):
        if not (person := signed_in(request)):
            return to_login()
        try:
            order = await application_call(person["employee_code"], "GET", f"/purchase-orders/{po_number[:20]}")
            receipts = await application_call(person["employee_code"], "GET", "/goods-receipts",
                                              params={"po_number": order["po_number"], "limit": 50})
            cases = await application_call(person["employee_code"], "GET", "/cases",
                                           params={"text": order["po_number"], "limit": 10})
        except ApplicationProblem as problem:
            return await problem_page(request, problem, "purchasing", "Purchase order")
        return await render(request, "order.html", "purchasing", order=order, receipts=receipts["results"],
                            cases=cases)

    return app


# --------------------------------------------------------------------------------- small helpers for the pages


def case_link(item: dict) -> str:
    """Where a request is shown in full: its invoice's case for a status change, otherwise its own case."""
    invoice_id = (item.get("proposed_values") or {}).get("invoice_id")
    if item["request_type"] == "update_invoice_status" and invoice_id:
        return f"/cases/invoice-{invoice_id}"
    return f"/cases/request-{item['request_id']}"


def decision_words(item: dict | None) -> dict | None:
    """What approving a request does, in words for the button and the line above it."""
    if not item:
        return None
    proposed = item.get("proposed_values") or {}
    status = proposed.get("routing_status") or proposed.get("status")
    if item["request_type"] in ("record_invoice", "update_invoice_status") and status == "ready_for_approval":
        return {"button": "Approve for payment", "effect": "The invoice becomes APPROVED for payment."}
    if item["request_type"] == "record_invoice" and status:
        label = formatting.status_label(status)
        return {"button": f"Approve: record as {label}",
                "effect": f"The invoice is recorded as {label.upper()}; it is not paid until the problem is solved."}
    return {"button": "Approve", "effect": "The change is made after the application checks it again."}


def case_trail(case: dict) -> list[dict]:
    """The four steps along the top of an invoice case: Received, Checked, Sent for approval, Decision."""
    history = case.get("history") or []

    def first(*starts) -> dict | None:
        return next((line for line in history if line["text"].startswith(starts)), None)

    def last(*starts) -> dict | None:
        return next((line for line in reversed(history) if line["text"].startswith(starts)), None)

    received, sent = first("Invoice file uploaded"), first("Sent for approval")
    decided = last("Approved for payment", "Recorded as", "Rejected by")
    checks = case.get("checks") or []
    passed = sum(1 for check in checks if check["passed"])
    status = case["status"]
    decision = {"approved": "Approved for payment", "rejected": "Rejected", "waiting": "Waiting",
                "on_hold": "Recorded on hold", "duplicate": "Recorded as duplicate",
                "exception": "Recorded as exception"}.get(status, formatting.status_label(status))
    return [
        {"name": "Received", "done": True,
         "words": formatting.when((received or sent)["at"]) if received or sent else ""},
        {"name": "Checked", "done": bool(checks), "words": f"{passed} of {len(checks)} passed" if checks else "not yet"},
        {"name": "Sent for approval", "done": bool(sent), "words": formatting.when(sent["at"]) if sent else "not yet"},
        {"name": "Manager decision", "done": status != "waiting", "now": status == "waiting",
         "words": decision + (f", {formatting.day(decided['at'])}" if decided and status != "waiting" else "")},
    ]
