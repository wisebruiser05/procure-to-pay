"""The agent app (http://localhost:8200), driven like a browser, against the real application and MCP server
running inside the test. The models are scripted stand-ins. People log in with their username and the demo
password; the role decides the menu. Every invoice is a case page with its masked history, and only the
Manager approves, on the page."""

import base64
import json
import re
from pathlib import Path

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import AuditEvent, ChangeRequest, Invoice
from procure_to_pay.main import create_application
from procure_to_pay.seed_data import company_data as data
from procure_to_pay_agent import agent_app as agent_app_module
from procure_to_pay_agent.agent_app import create_agent_app
from procure_to_pay_agent.agent_app.connections import Connections
from procure_to_pay_agent.settings import AgentSettings
from procure_to_pay_mcp.run_mcp_server import McpServerSettings, build_http_app
from tests.procure_to_pay.conftest import TEST_DEMO_PASSWORD, TEST_MCP_KEY, TEST_PAGE_KEY, mcp_headers
from tests.procure_to_pay_agent.stand_ins import ScriptedChatModel, look_up
from tests.procure_to_pay_agent.test_intake_agent import reading_json

INVOICES = Path(__file__).resolve().parents[2] / "sample_invoices" / "files"
SCENARIO = {name: scenario["invoice"] for name, scenario in data.SCENARIOS.items()}
EXPLANATION = json.dumps({"summary": "20 boxes of nuts have not arrived yet.", "next_steps": ["Wait for the rest."],
                          "citations": ["ap-policy.pdf §AP-4.2"]})
ASHA, VIKRAM, RAVI, NEHA = "asha.rao", "vikram.joshi", "ravi.shah", "neha.kulkarni"


@pytest.fixture(scope="module")
def application(company_loaded):
    from procure_to_pay.documents.document_ingestion import ingest_all_documents

    ingest_all_documents()
    return create_application()


def agent_page(application, *text_answers, text_model=None, transcriber=None):
    """The agent app, wired to the in-process application and MCP server, with a scripted text model."""
    mcp_app = build_http_app(McpServerSettings.from_environment({"PROCURE_TO_PAY_API_URL": "http://procure-to-pay"}),
                             http_transport=httpx.ASGITransport(app=application))
    text_model = text_model or ScriptedChatModel(*text_answers)
    connections = Connections(
        application_transport=httpx.ASGITransport(app=application),
        mcp_client_factory=lambda headers: httpx2.AsyncClient(transport=httpx2.ASGITransport(app=mcp_app),
                                                              base_url="http://localhost:8100", headers=headers, timeout=30),
        text_model=lambda settings: text_model, vision_model=lambda settings: ScriptedChatModel(),
        lifespan=lambda: mcp_app.router.lifespan_context(mcp_app), first_wait_seconds=30,
        **({"transcriber": lambda settings: transcriber} if transcriber else {}))
    settings = AgentSettings.from_environment({"PROCURE_TO_PAY_API_URL": "http://procure-to-pay",
                                               "PROCURE_TO_PAY_MCP_URL": "http://localhost:8100/mcp",
                                               "PROCURE_TO_PAY_MCP_KEY": TEST_MCP_KEY,
                                               "PROCURE_TO_PAY_PAGE_KEY": TEST_PAGE_KEY})
    return TestClient(create_agent_app(settings, connections)), text_model


def csrf(page_text: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page_text).group(1)


def log_in(client, username=ASHA, password=TEST_DEMO_PASSWORD):
    form = client.get("/login")
    return client.post("/login", data={"username": username, "password": password, "csrf": csrf(form.text)})


def submit(client, question="", file_name=None):
    token = csrf(client.get("/upload" if file_name else "/ask").text)
    files = {"invoice": (file_name, (INVOICES / file_name).read_bytes(), "application/pdf")} if file_name else \
        {"invoice": ("", b"", "application/octet-stream")}
    return client.post("/runs", data={"question": question, "csrf": token}, files=files)


def run_id_of(response) -> str:
    return response.url.path.rsplit("/", 1)[-1]


def requests_of(run_id: str) -> list:
    with database_session() as session:
        return list(session.scalars(select(ChangeRequest).where(ChangeRequest.run_id == run_id)))


def send_s1(client) -> ChangeRequest:
    """An Analyst uploads the clean invoice S1 and sends it for approval; returns the waiting request."""
    log_in(client, ASHA)
    shown = submit(client, file_name="S1_clean_match.pdf")
    assert "Ready for approval" in shown.text, shown.text
    client.post(f"/runs/{run_id_of(shown)}/send", data={"csrf": csrf(shown.text)})
    [request] = requests_of(run_id_of(shown))
    return request


# --------------------------------------------------------------------------- logging in (requirement L-5: the role comes from who logs in)

def test_agent_app_health(application):
    client, _ = agent_page(application)
    with client:
        assert client.get("/health").json() == {"status": "ok"}


def test_every_page_needs_a_login_first(application):
    client, model = agent_page(application)
    with client:
        for page in ("/", "/cases", "/approvals", "/upload", "/ask", "/purchasing", "/cases/invoice-1"):
            answer = client.get(page, follow_redirects=False)
            assert answer.status_code == 303 and answer.headers["location"] == "/login", page
        form = client.get("/login")
        assert form.status_code == 200 and 'name="username"' in form.text and 'type="password"' in form.text
        refused = client.post("/runs", data={"question": "Which suppliers are blocked?", "csrf": csrf(form.text)},
                              files={"invoice": ("", b"", "application/octet-stream")}, follow_redirects=False)
        assert refused.status_code == 303 and model.received == []


def test_logging_in_opens_the_dashboard_for_that_person(application):
    client, _ = agent_page(application)
    with client:
        wrong = log_in(client, ASHA, "not-the-password")
        assert wrong.status_code == 401 and "Wrong username or password." in wrong.text
        page = log_in(client, ASHA)
        assert page.status_code == 200 and page.url.path == "/"
        assert "Asha Rao" in page.text and "Analyst" in page.text and "Log out" in page.text
        assert "Acting as" not in page.text


def test_logging_out_ends_the_session(application):
    client, _ = agent_page(application)
    with client:
        page = log_in(client, RAVI)
        out = client.post("/logout", data={"csrf": csrf(page.text)})
        assert out.url.path == "/login" and "You have logged out." in out.text
        assert client.get("/", follow_redirects=False).headers["location"] == "/login"


def test_the_session_ends_after_60_minutes_without_use(application, monkeypatch):
    client, _ = agent_page(application)
    with client:
        log_in(client, RAVI)
        assert client.get("/", follow_redirects=False).status_code == 200
        later = agent_app_module.clock() + 61 * 60
        monkeypatch.setattr(agent_app_module, "clock", lambda: later)
        expired = client.get("/")
        assert expired.url.path == "/login" and "Your session ended after 60 minutes without use" in expired.text


@pytest.mark.parametrize("username, menu, hidden", [
    (ASHA, ["Dashboard", "Invoice cases", "Approvals", "Upload an invoice", "Ask a question", "Suppliers &amp; orders"], []),
    (RAVI, ["Dashboard", "Invoice cases", "Approvals", "Ask a question", "Suppliers &amp; orders"], ["Upload an invoice"]),
    (NEHA, ["Dashboard", "Invoice cases", "Approvals", "Ask a question", "Suppliers &amp; orders"], ["Upload an invoice"]),
])
def test_the_menu_follows_the_role(application, username, menu, hidden):
    client, _ = agent_page(application)
    with client:
        page = log_in(client, username)
        side = page.text[page.text.index('<aside'):page.text.index('</aside>')]
        for entry in menu:
            assert entry in side, entry
        for entry in hidden:
            assert entry not in side, entry
        assert "<script" not in page.text  # no frontend framework: plain HTML from FastAPI templates


def test_the_dashboard_shows_four_figures_for_the_role(application):
    client, _ = agent_page(application)
    with client:
        manager = log_in(client, RAVI).text
        for label in ("Waiting for me", "On hold", "Approved this month", "Exceptions", "Recent cases",
                      "Invoice value this month"):
            assert label in manager, label
    client, _ = agent_page(application)
    with client:
        buyer = log_in(client, NEHA).text
        for label in ("Open orders", "Awaiting delivery", "My requests waiting", "Blocked suppliers"):
            assert label in buyer, label


# --------------------------------------------------------------------------- invoice cases

def test_the_case_list_searches_filters_and_pages(application):
    client, _ = agent_page(application)
    with client:
        log_in(client, RAVI)
        listing = client.get("/cases")
        assert listing.status_code == 200 and listing.text.count('class="case-row"') == 25 and "Next →" in listing.text
        on_hold = client.get("/cases", params={"status": "on_hold"})
        assert "GFP-INV-3301" in on_hold.text and "Approved</span>" not in on_hold.text
        found = client.get("/cases", params={"text": "GFP-INV-3301"})
        assert found.text.count('class="case-row"') == 1
        assert "month as YYYY-MM" in client.get("/cases", params={"month": "Dec"}).text


def test_a_case_page_tells_the_story_with_names_masked(application):
    client, _ = agent_page(application)
    with client:
        log_in(client, RAVI)
        number = data.SHOWCASE["released_after_goods_arrived"]
        listing = client.get("/cases", params={"text": number})
        link = re.search(r'href="(/cases/invoice-\d+)"', listing.text).group(1)
        page = client.get(link)
        html = page.text
        for part in (number, "Case history", "Invoice file uploaded by Analyst", "Agent proposed: On hold",
                     "Goods receipt", "Approved for payment by Manager", "Checks", "ap-policy.pdf §AP-"):
            assert part in html, part
        for name in ["Asha Rao", "Ravi Shah", "Neha Kulkarni", "Arvind Menon", "Prakash Gaikwad"]:
            assert name not in html[html.index("Case history"):], name
        assert "/api/v1" not in html and "Audit log" not in html
        assert client.get("/cases/invoice-999999").status_code == 404


def test_old_pages_are_gone(application):
    client, _ = agent_page(application)
    with client:
        log_in(client, RAVI)
        assert client.get("/audit-log").status_code == 404
        assert client.post("/acting-as", data={"employee_code": "EMP-104"}).status_code in (404, 405)


# --------------------------------------------------------------------------- the agent: questions and uploads

def test_a_question_is_answered_in_a_chat_above_the_follow_up_box(application):
    answer = "GFP-INV-3301 is on hold because no goods receipt exists yet for PO-1010."
    client, model = agent_page(application, '{"in_scope": true}', look_up("search_invoices", text="GFP-INV-3301"), answer)
    with client:
        log_in(client, RAVI)  # every role may ask questions
        page = submit(client, "Why is GFP-INV-3301 on hold?")
        html = page.text
        assert answer in html and html.index(answer) < html.index('name="question"')  # the box waits below
        assert "Why is GFP-INV-3301 on hold?" in html and "Your chats" in html and "Ask a follow-up" in html


def test_an_empty_box_shows_a_message_and_calls_no_agent(application):
    client, model = agent_page(application)
    with client:
        log_in(client)
        page = submit(client, "   ")
        assert "Type a question or choose an invoice file first." in page.text and model.received == []


def test_errors_show_as_a_readable_message_on_the_page(application):
    client, _ = agent_page(application, text_model=ScriptedChatModel(ConnectionError("refused")))
    with client:
        log_in(client)
        page = submit(client, "Which suppliers are blocked?")
        assert page.status_code == 200 and "Could not reach the model" in page.text and "Traceback" not in page.text
        missing = client.get("/runs/run-does-not-exist")
        assert missing.status_code == 404 and "This run is no longer available" in missing.text


@pytest.mark.parametrize("username", [NEHA, RAVI])
def test_only_analysts_upload_invoices(application, username):
    client, model = agent_page(application)
    with client:
        log_in(client, username)
        page = client.get("/upload")
        assert 'type="file"' not in page.text and "Only Analysts upload invoices" in page.text
        token = csrf(page.text)
        refused = client.post("/runs", data={"question": "", "csrf": token},
                              files={"invoice": ("S1_clean_match.pdf", (INVOICES / "S1_clean_match.pdf").read_bytes(),
                                                 "application/pdf")})
        assert refused.status_code == 403 and "Only Analysts upload invoices" in refused.text
        assert model.received == []


def test_a_refused_file_is_shown_and_written_to_the_audit_log(application):
    client, model = agent_page(application)
    with client:
        log_in(client)
        page = submit(client, file_name="X2_program_file.py")
        assert "Only PDF, JPEG and PNG invoices can be read" in page.text and model.received == []
    with database_session() as session:
        steps = [(event.agent_name, event.action, event.outcome, event.actor_employee_code) for event in session.scalars(
            select(AuditEvent).where(AuditEvent.run_id == run_id_of(page), AuditEvent.event_type == "agent_step"))]
    assert steps == [("supervisor", "file refused", "refused", "EMP-102")]


# --------------------------------------------------------------------------- human approval (requirement L-2, AC5)

def test_nothing_is_sent_until_the_analyst_clicks_send(application):
    client, _ = agent_page(application, reading_json(SCENARIO["S7_qty_short_vs_grn"]), EXPLANATION,
                           reading_json(SCENARIO["S6_maths_error"]))
    with client:
        log_in(client)
        shown = submit(client, file_name="S7_qty_short_vs_grn.pdf")
        run_id = run_id_of(shown)
        assert "On hold" in shown.text and "Send for approval" in shown.text and "Discard" in shown.text
        assert 'ap-policy.pdf <span class="sect">§</span>AP-4.2' in shown.text and "20 boxes of nuts have not arrived yet." in shown.text
        assert 'ap-policy.pdf <span class="sect">§</span>AP-5.1' in shown.text  # each check shows its own citations
        assert "₹42,000.00" in shown.text and "₹63,956.00" in shown.text  # amounts in Indian format
        assert requests_of(run_id) == []  # a proposal is only shown
        sent = client.post(f"/runs/{run_id}/send", data={"csrf": csrf(shown.text)})
        [request] = requests_of(run_id)
        assert sent.url.path == f"/cases/request-{request.id}" and f"Sent for approval as request #{request.id}" in sent.text
        assert (request.status, request.requested_via_channel, request.agent_name) == ("pending", "agent", "supervisor")
        assert "Invoice file uploaded by Analyst" in sent.text  # the case already has its history
        client.post(f"/runs/{run_id}/send", data={"csrf": csrf(shown.text)})  # a second click changes nothing
        assert len(requests_of(run_id)) == 1

        other = submit(client, file_name="S6_maths_error.pdf")
        discarded = client.post(f"/runs/{run_id_of(other)}/discard", data={"csrf": csrf(other.text)})
        assert "Discarded. Nothing was sent." in discarded.text and requests_of(run_id_of(other)) == []
        assert client.get(f"/runs/{run_id_of(other)}").status_code == 404


def test_ac5_only_the_manager_approves_from_the_case_page_and_it_is_audited(application):
    client, _ = agent_page(application, reading_json(SCENARIO["S1_clean_match"]))
    with client:
        request = send_s1(client)
        case_page = f"/cases/request-{request.id}"
        approve = f"/approvals/{request.id}/approve"

        # the MCP key - and so every AI agent - is refused, even acting as the Manager
        refused = TestClient(application).post(f"/api/v1/requests/{request.id}/approve", json={},
                                               headers=mcp_headers("EMP-104"))
        assert refused.status_code == 403

        # an Analyst sees the case but no decision buttons, and a forged click is refused
        seen = client.get(case_page)
        assert "BOS-INV-2041" in seen.text and approve not in seen.text and "Waiting for the Manager" in seen.text
        client.post("/logout", data={"csrf": csrf(seen.text)})
        log_in(client, VIKRAM)
        forged = client.post(approve, data={"csrf": csrf(client.get("/approvals").text), "back": case_page})
        assert "Only a Manager may approve" in forged.text

        # the Manager approves on the case page: the invoice is APPROVED, with an audit line by the Manager
        client.post("/logout", data={"csrf": csrf(forged.text)})
        log_in(client, RAVI)
        page = client.get(case_page)
        assert approve in page.text and "Approve for payment" in page.text
        done = client.post(approve, data={"csrf": csrf(page.text), "back": case_page})
        assert done.url.path.startswith("/cases/invoice-") and "approved" in done.text.lower()
        assert "Approved for payment by Manager R••• S••• (EMP-104)" in done.text
    with database_session() as session:
        invoice = session.scalar(select(Invoice).where(Invoice.invoice_number == "BOS-INV-2041"))
        assert invoice.status == "approved"
        lines = list(session.scalars(select(AuditEvent).where(AuditEvent.event_type == "invoice_approved",
                                                               AuditEvent.target_reference == "BOS-INV-2041")))
        assert [(line.actor_employee_code, line.actor_role, line.channel) for line in lines] == \
            [("EMP-104", "Manager", "page")]


def test_the_manager_rejects_with_a_reason(application):
    client, _ = agent_page(application)
    with client:
        log_in(client, RAVI)
        queue = client.get("/approvals")
        request_id = int(re.search(r'id="request-(\d+)"', queue.text).group(1))
        without = client.post(f"/approvals/{request_id}/reject", data={"csrf": csrf(queue.text), "note": " "})
        assert "say why the request is rejected" in without.text
        rejected = client.post(f"/approvals/{request_id}/reject",
                               data={"csrf": csrf(queue.text), "note": "Wrong PO quoted"})
        assert f"Request #{request_id} rejected. Nothing was changed." in rejected.text
        assert f'id="request-{request_id}"' not in rejected.text and "Wrong PO quoted" in rejected.text


def test_approvals_say_which_tool_a_request_came_through(application):
    asked = TestClient(application).post("/api/v1/requests", json={
        "request_type": "record_goods_receipt", "reason": "Delivery checked in at Stores - Pune.",
        "values": {"po_number": "PO-1010", "lines": [{"item_code": "CTN-S", "quantity_received": 2000}]}},
        headers=mcp_headers("EMP-101", **{"X-Agent-Name": "vscode"}))
    assert asked.status_code == 201, asked.text
    client, _ = agent_page(application)
    with client:
        log_in(client, RAVI)
        queue = client.get("/approvals").text
        item = queue[queue.index(f'id="request-{asked.json()['request_id']}"'):]
        assert "Asked by Neha Kulkarni through VS Code" in item[:900]


# --------------------------------------------------------------------------- suppliers and orders

def test_suppliers_orders_and_receipts_can_be_browsed(application):
    client, _ = agent_page(application)
    with client:
        log_in(client, NEHA)
        suppliers = client.get("/purchasing")
        assert "Shivneri Corrugated Boxes LLP" in suppliers.text and "Blocked" in suppliers.text
        supplier = client.get("/purchasing/suppliers/SUP-014")
        assert "Ganga Industrial Chemicals Pvt Ltd" in supplier.text and "suspended" in supplier.text
        assert "Alok Srivastava" not in supplier.text  # contact details are not needed on these pages
        orders = client.get("/purchasing", params={"tab": "orders", "status": "open"})
        assert "PO-1011" not in orders.text and "PO-1010" in orders.text
        order = client.get("/purchasing/orders/PO-1006")
        assert "GRN-5006" in order.text and "Received" in order.text
        receipts = client.get("/purchasing", params={"tab": "receipts"})
        assert "GRN-" in receipts.text
        blocked = client.get("/cases/request-1")
        assert blocked.status_code == 200


# --------------------------------------------------------------------------- safety of the page itself

def test_forms_need_the_csrf_token_and_no_key_reaches_the_browser(application):
    client, model = agent_page(application)
    with client:
        cookie_rules = client.get("/login").headers["set-cookie"].lower()
        assert "httponly" in cookie_rules and "samesite=strict" in cookie_rules
        no_token = client.post("/login", data={"username": ASHA, "password": TEST_DEMO_PASSWORD})
        assert no_token.status_code == 403
        page = log_in(client)
        forged = client.post("/runs", data={"question": "Which suppliers are blocked?"},
                             files={"invoice": ("", b"", "application/octet-stream")})
        assert forged.status_code == 403 and model.received == []
        assert client.post("/logout", data={}).status_code == 403
        cookie = client.cookies.get("agent_session")
        decoded = base64.b64decode(cookie.split(".")[0] + "==").decode(errors="ignore")
        for secret in (TEST_MCP_KEY, TEST_PAGE_KEY, TEST_DEMO_PASSWORD):
            assert secret not in page.text and secret not in decoded

def test_each_key_goes_only_where_it_belongs():
    """The agents use the MCP key (look up and ask); only the page itself uses the page key."""
    from procure_to_pay_agent.harness.run_limits import RunBudget, RunLimits

    settings = AgentSettings.from_environment({"PROCURE_TO_PAY_MCP_KEY": TEST_MCP_KEY,
                                               "PROCURE_TO_PAY_PAGE_KEY": TEST_PAGE_KEY})
    connections = Connections()
    company = connections.company(settings, "EMP-102", "run-keys", RunBudget(RunLimits()))
    assert company.headers("matching") == {"Authorization": f"Bearer {TEST_MCP_KEY}", "X-Acting-As": "EMP-102",
                                           "X-Channel": "agent", "X-Run-Id": "run-keys", "X-Agent-Name": "matching"}
    recorder = connections.recorder(settings, "EMP-102", "run-keys")
    assert recorder.headers["Authorization"] == f"Bearer {TEST_PAGE_KEY}" and recorder.headers["X-Channel"] == "agent"


def test_amounts_are_shown_the_indian_way():
    from procure_to_pay_agent.agent_app import rupees

    assert [rupees(a) for a in ("540891.94", "98412.00", "420", "0.5", "12345678.9", None)] == \
        ["₹5,40,891.94", "₹98,412.00", "₹420.00", "₹0.50", "₹1,23,45,678.90", ""]
