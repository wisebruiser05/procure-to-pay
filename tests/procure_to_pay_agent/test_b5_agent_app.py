"""The agent page (http://localhost:8200), driven like a browser, against the real application and MCP server
running inside the test. The models are scripted stand-ins. Level 3: "Acting as" instead of signing in,
and the page's own Approvals and Audit log views - the only place a Manager approves."""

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
from procure_to_pay_agent.agent_app import create_agent_app
from procure_to_pay_agent.agent_app.connections import Connections
from procure_to_pay_agent.settings import AgentSettings
from procure_to_pay_mcp.run_mcp_server import McpServerSettings, build_http_app
from tests.procure_to_pay.conftest import (
    ANALYST,
    MANAGER,
    PROCUREMENT,
    SECOND_ANALYST,
    TEST_MCP_KEY,
    TEST_PAGE_KEY,
    mcp_headers,
)
from tests.procure_to_pay_agent.stand_ins import ScriptedChatModel, look_up
from tests.procure_to_pay_agent.test_b3_intake import reading_json

INVOICES = Path(__file__).resolve().parents[2] / "fixtures" / "invoices"
SCENARIO = {name: scenario["invoice"] for name, scenario in data.SCENARIOS.items()}
EXPLANATION = json.dumps({"summary": "20 boxes of nuts have not arrived yet.", "next_steps": ["Wait for the rest."],
                          "citations": ["ap-policy.pdf §AP-4.2"]})


@pytest.fixture(scope="module")
def application(company_loaded):
    from procure_to_pay.documents.document_ingestion import ingest_all_documents

    ingest_all_documents()
    return create_application()


def agent_page(application, *text_answers, text_model=None):
    """The agent app, wired to the in-process application and MCP server, with a scripted text model."""
    mcp_app = build_http_app(McpServerSettings.from_environment({"PROCURE_TO_PAY_API_URL": "http://procure-to-pay"}),
                             http_transport=httpx.ASGITransport(app=application))
    text_model = text_model or ScriptedChatModel(*text_answers)
    connections = Connections(
        application_transport=httpx.ASGITransport(app=application),
        mcp_client_factory=lambda headers: httpx2.AsyncClient(transport=httpx2.ASGITransport(app=mcp_app),
                                                              base_url="http://localhost:8100", headers=headers, timeout=30),
        text_model=lambda settings: text_model, vision_model=lambda settings: ScriptedChatModel(),
        lifespan=lambda: mcp_app.router.lifespan_context(mcp_app), first_wait_seconds=30)
    settings = AgentSettings.from_environment({"PROCURE_TO_PAY_API_URL": "http://procure-to-pay",
                                               "PROCURE_TO_PAY_MCP_URL": "http://localhost:8100/mcp",
                                               "PROCURE_TO_PAY_MCP_KEY": TEST_MCP_KEY,
                                               "PROCURE_TO_PAY_PAGE_KEY": TEST_PAGE_KEY})
    return TestClient(create_agent_app(settings, connections)), text_model


def csrf(page_text: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page_text).group(1)


def act_as(client, employee_code=ANALYST):
    token = csrf(client.get("/").text)
    return client.post("/acting-as", data={"employee_code": employee_code, "csrf": token})


def submit(client, question="", file_name=None):
    token = csrf(client.get("/").text)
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
    act_as(client, ANALYST)
    shown = submit(client, file_name="S1_clean_match.pdf")
    assert "Ready for approval" in shown.text, shown.text
    client.post(f"/runs/{run_id_of(shown)}/send", data={"csrf": csrf(shown.text)})
    [request] = requests_of(run_id_of(shown))
    return request


# --------------------------------------------------------------------------- the simple UI rules (G-*)

def test_agent_app_health(application):
    client, _ = agent_page(application)
    with client:
        assert client.get("/health").json() == {"status": "ok"}


def test_the_page_asks_who_you_are_acting_as_first(application):
    client, model = agent_page(application)
    with client:
        first = client.get("/")
        assert first.status_code == 200 and "Who are you acting as?" in first.text
        for person in ("Neha Kulkarni · Procurement", "Asha Rao · Analyst", "Vikram Joshi · Analyst",
                       "Ravi Shah · Manager"):
            assert person in first.text, person
        refused = client.post("/runs", data={"question": "Which suppliers are blocked?", "csrf": csrf(first.text)},
                              files={"invoice": ("", b"", "application/octet-stream")})
        assert "Choose who you are acting as first" in refused.text and model.received == []
        nobody = client.post("/acting-as", data={"employee_code": "EMP-999", "csrf": csrf(first.text)})
        assert nobody.status_code == 400 and "Choose one of the people" in nobody.text


def test_the_page_is_server_rendered_with_three_views(application):
    client, _ = agent_page(application)
    with client:
        page = act_as(client)
        assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
        html = page.text
        for part in ('<form', 'name="question"', 'type="file"', 'name="invoice"', ">Submit<",
                     "You are now acting as Asha Rao (Analyst).", 'href="/approvals"', 'href="/audit-log"'):
            assert part in html, part
        assert "<script" not in html  # no frontend framework: plain HTML from FastAPI templates


def test_a_question_is_answered_below_the_form(application):
    answer = "GFP-INV-3301 is on hold because no goods receipt exists yet for PO-1010."
    client, model = agent_page(application, '{"in_scope": true}', look_up("search_invoices", text="GFP-INV-3301"), answer)
    with client:
        act_as(client, MANAGER)  # every role may ask questions
        page = submit(client, "Why is GFP-INV-3301 on hold?")
        html = page.text
        assert answer in html and html.index('name="question"') < html.index(answer)  # below the form, same page
        assert "Why is GFP-INV-3301 on hold?" in html and "scope-check" in html  # the question and the steps


def test_an_empty_box_shows_a_message_and_calls_no_agent(application):
    client, model = agent_page(application)
    with client:
        act_as(client)
        page = submit(client, "   ")
        assert "Type a question or choose an invoice file first." in page.text and model.received == []


def test_errors_show_as_a_readable_message_on_the_page(application):
    client, _ = agent_page(application, text_model=ScriptedChatModel(ConnectionError("refused")))
    with client:
        act_as(client)
        page = submit(client, "Which suppliers are blocked?")
        assert page.status_code == 200 and "Could not reach the model" in page.text and "Traceback" not in page.text
        missing = client.get("/runs/run-does-not-exist")
        assert missing.status_code == 404 and "This run is no longer available" in missing.text


@pytest.mark.parametrize("person", [PROCUREMENT, MANAGER])
def test_only_analysts_upload_invoices(application, person):
    client, model = agent_page(application)
    with client:
        page = act_as(client, person)
        assert 'type="file"' not in page.text and "Only Analysts upload invoices" in page.text
        refused = submit(client, file_name="S1_clean_match.pdf")
        assert refused.status_code == 403 and "Only Analysts upload invoices" in refused.text
        assert model.received == []


def test_a_refused_file_is_shown_and_written_to_the_audit_log(application):
    client, model = agent_page(application)
    with client:
        act_as(client)
        page = submit(client, file_name="X2_program_file.py")
        assert "Only PDF, JPEG and PNG invoices can be read" in page.text and model.received == []
    with database_session() as session:
        steps = [(event.agent_name, event.action, event.outcome, event.actor_employee_code) for event in session.scalars(
            select(AuditEvent).where(AuditEvent.run_id == run_id_of(page), AuditEvent.event_type == "agent_step"))]
    assert steps == [("supervisor", "file refused", "refused", ANALYST)]


# --------------------------------------------------------------------------- human approval (L-2, AC5)

def test_nothing_is_sent_until_the_analyst_clicks_send(application):
    client, _ = agent_page(application, reading_json(SCENARIO["S7_qty_short_vs_grn"]), EXPLANATION,
                           reading_json(SCENARIO["S6_maths_error"]))
    with client:
        act_as(client)
        shown = submit(client, file_name="S7_qty_short_vs_grn.pdf")
        run_id = run_id_of(shown)
        assert "On hold" in shown.text and "Send for approval" in shown.text and "Discard" in shown.text
        assert "ap-policy.pdf §AP-4.2" in shown.text and "20 boxes of nuts have not arrived yet." in shown.text
        assert "ap-policy.pdf §AP-5.1" in shown.text  # each check shows its own citations
        assert "₹42,000.00" in shown.text and "₹63,956.00" in shown.text  # amounts in Indian format
        assert requests_of(run_id) == []  # a proposal is only shown
        sent = client.post(f"/runs/{run_id}/send", data={"csrf": csrf(shown.text)})
        [request] = requests_of(run_id)
        assert f"Request #{request.id} sent" in sent.text and f"/approvals#request-{request.id}" in sent.text
        assert (request.status, request.requested_via_channel, request.agent_name) == ("pending", "agent", "supervisor")
        assert "Send for approval" not in sent.text  # sent once only
        client.post(f"/runs/{run_id}/send", data={"csrf": csrf(shown.text)})  # a second click changes nothing
        assert len(requests_of(run_id)) == 1

        other = submit(client, file_name="S6_maths_error.pdf")
        discarded = client.post(f"/runs/{run_id_of(other)}/discard", data={"csrf": csrf(other.text)})
        assert "Discarded" in discarded.text and requests_of(run_id_of(other)) == []
        assert client.get(f"/runs/{run_id_of(other)}").status_code == 404


def test_ac5_only_the_manager_on_the_page_approves_and_it_is_audited(application):
    client, _ = agent_page(application, reading_json(SCENARIO["S1_clean_match"]))
    with client:
        request = send_s1(client)
        approve = f"/approvals/{request.id}/approve"

        # the MCP key - and so every AI agent - is refused, even acting as the Manager
        refused = TestClient(application).post(f"/api/v1/requests/{request.id}/approve", json={},
                                               headers=mcp_headers(MANAGER))
        assert refused.status_code == 403

        # an Analyst on the page sees the request but has no buttons, and a forged click is refused
        queue = client.get("/approvals")
        assert f'id="request-{request.id}"' in queue.text and approve not in queue.text
        act_as(client, SECOND_ANALYST)
        forged = client.post(approve, data={"csrf": csrf(client.get("/approvals").text)})
        assert "Only a Manager may approve" in forged.text

        # the Manager approves on the page: the invoice is APPROVED, with an audit line by the Manager
        act_as(client, MANAGER)
        queue = client.get("/approvals")
        assert approve in queue.text and "Approve" in queue.text
        done = client.post(approve, data={"csrf": csrf(queue.text)})
        assert f"Request #{request.id} approved" in done.text and "APPROVED" in done.text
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
        act_as(client, MANAGER)
        queue = client.get("/approvals")
        request_id = int(re.search(r'id="request-(\d+)"', queue.text).group(1))
        without = client.post(f"/approvals/{request_id}/reject", data={"csrf": csrf(queue.text), "note": " "})
        assert "say why the request is rejected" in without.text
        rejected = client.post(f"/approvals/{request_id}/reject",
                               data={"csrf": csrf(queue.text), "note": "Wrong PO quoted"})
        assert f"Request #{request_id} rejected. Nothing was changed." in rejected.text
        assert f'id="request-{request_id}"' not in rejected.text and "Wrong PO quoted" in rejected.text


def test_the_audit_log_view_shows_one_run_masked_and_in_pages(application):
    client, _ = agent_page(application, reading_json(SCENARIO["S7_qty_short_vs_grn"]), EXPLANATION)
    with client:
        act_as(client)
        shown = submit(client, file_name="S7_qty_short_vs_grn.pdf")
        run_id = run_id_of(shown)
        log = client.get("/audit-log", params={"run_id": run_id})
        assert log.status_code == 200 and run_id in log.text
        for step in ("file accepted", "matching", "proposed: on hold"):
            assert step in log.text, step
        rows = re.findall(r'<tr class="\w+">', log.text)
        shown_runs = re.findall(r'<a href="/audit-log\?run_id=([^"]+)">', log.text)
        assert rows and shown_runs == [run_id] * len(rows)  # only this run's lines, each with its run id
        everything = client.get("/audit-log")
        assert "page 1 of" in everything.text and "Older →" in everything.text  # 50 lines a page
        assert "page 2 of" in client.get("/audit-log", params={"page": 2}).text
        assert "Kavya Menon" not in everything.text  # personal data stays masked


# --------------------------------------------------------------------------- safety of the page itself

def test_forms_need_the_csrf_token_and_no_key_reaches_the_browser(application):
    client, model = agent_page(application)
    with client:
        cookie_rules = client.get("/").headers["set-cookie"].lower()
        assert "httponly" in cookie_rules and "samesite=strict" in cookie_rules
        page = act_as(client)
        forged = client.post("/runs", data={"question": "Which suppliers are blocked?"},
                             files={"invoice": ("", b"", "application/octet-stream")})
        assert forged.status_code == 403 and model.received == []
        assert client.post("/acting-as", data={"employee_code": MANAGER}).status_code == 403
        cookie = client.cookies.get("agent_session")
        decoded = base64.b64decode(cookie.split(".")[0] + "==").decode(errors="ignore")
        for key in (TEST_MCP_KEY, TEST_PAGE_KEY):
            assert key not in page.text and key not in decoded


def test_each_key_goes_only_where_it_belongs():
    """The agents use the MCP key (look up and ask); only the page itself uses the page key."""
    from procure_to_pay_agent.harness.run_limits import RunBudget, RunLimits

    settings = AgentSettings.from_environment({"PROCURE_TO_PAY_MCP_KEY": TEST_MCP_KEY,
                                               "PROCURE_TO_PAY_PAGE_KEY": TEST_PAGE_KEY})
    connections = Connections()
    company = connections.company(settings, ANALYST, "run-keys", RunBudget(RunLimits()))
    assert company.headers("matching") == {"Authorization": f"Bearer {TEST_MCP_KEY}", "X-Acting-As": ANALYST,
                                           "X-Channel": "agent", "X-Run-Id": "run-keys", "X-Agent-Name": "matching"}
    recorder = connections.recorder(settings, ANALYST, "run-keys")
    assert recorder.headers["Authorization"] == f"Bearer {TEST_PAGE_KEY}" and recorder.headers["X-Channel"] == "agent"


def test_amounts_are_shown_the_indian_way():
    from procure_to_pay_agent.agent_app import rupees

    assert [rupees(a) for a in ("540891.94", "98412.00", "420", "0.5", "12345678.9", None)] == \
        ["₹5,40,891.94", "₹98,412.00", "₹420.00", "₹0.50", "₹1,23,45,678.90", ""]
