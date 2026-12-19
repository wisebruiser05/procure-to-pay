"""Phase B5: the agent page (http://localhost:8200), driven like a browser, against the real application and
MCP server running inside the test. The models are scripted stand-ins."""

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
from procure_to_pay.services import change_requests, invoice_approvals, users_and_api_keys
from procure_to_pay.services.errors import NotAllowed
from procure_to_pay_agent.agent_app import create_agent_app
from procure_to_pay_agent.agent_app.connections import Connections
from procure_to_pay_agent.settings import AgentSettings
from procure_to_pay_mcp.run_mcp_server import McpServerSettings, build_http_app
from tests.procure_to_pay.conftest import DEMO_PASSWORD, acting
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
                                               "PROCURE_TO_PAY_MCP_URL": "http://localhost:8100/mcp"})
    return TestClient(create_agent_app(settings, connections)), text_model


def csrf(page_text: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', page_text).group(1)


def sign_in(client, username="asha.rao", password=DEMO_PASSWORD):
    token = csrf(client.get("/sign-in").text)
    return client.post("/sign-in", data={"username": username, "password": password, "csrf": token})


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


# --------------------------------------------------------------------------- the simple UI rules (G-*)

def test_agent_app_health(application):
    client, _ = agent_page(application)
    with client:
        assert client.get("/health").json() == {"status": "ok"}


def test_the_page_is_one_server_rendered_page(application):
    client, _ = agent_page(application)
    with client:
        assert client.get("/", follow_redirects=False).headers["location"] == "/sign-in"
        page = sign_in(client)
        assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
        html = page.text
        for part in ('<form', 'name="question"', 'type="file"', 'name="invoice"', ">Submit<", "Asha Rao", "Analyst"):
            assert part in html, part
        assert "<script" not in html  # no frontend framework: plain HTML from FastAPI templates


def test_a_question_is_answered_below_the_form(application):
    answer = "GFP-INV-3301 is on hold because no goods receipt exists yet for PO-1010."
    client, model = agent_page(application, '{"in_scope": true}', look_up("search_invoices", text="GFP-INV-3301"), answer)
    with client:
        sign_in(client)
        page = submit(client, "Why is GFP-INV-3301 on hold?")
        html = page.text
        assert answer in html and html.index("<form") < html.index(answer)  # below the form, same page
        assert "Why is GFP-INV-3301 on hold?" in html and "scope-check" in html  # the question and the steps


def test_an_empty_box_shows_a_message_and_calls_no_agent(application):
    client, model = agent_page(application)
    with client:
        sign_in(client)
        page = submit(client, "   ")
        assert "Type a question or choose an invoice file first." in page.text and model.received == []


def test_errors_show_as_a_readable_message_on_the_page(application):
    client, _ = agent_page(application, text_model=ScriptedChatModel(ConnectionError("refused")))
    with client:
        wrong = sign_in(client, password="not-the-password")
        assert "Wrong username or password." in wrong.text and "Traceback" not in wrong.text
        sign_in(client)
        page = submit(client, "Which suppliers are blocked?")
        assert page.status_code == 200 and "Could not reach the model" in page.text and "Traceback" not in page.text
        missing = client.get("/runs/run-does-not-exist")
        assert missing.status_code == 404 and "This run is no longer available" in missing.text


def test_procurement_cannot_upload_invoices(application):
    client, model = agent_page(application)
    with client:
        page = sign_in(client, "neha.kulkarni")
        assert 'type="file"' not in page.text and "Only Analysts upload invoices" in page.text
        refused = submit(client, file_name="S1_clean_match.pdf")
        assert "Only Analysts can upload invoices" in refused.text and model.received == []
        client.cookies.clear()
        admin = sign_in(client, "arjun.nair")
        assert "Admin" in admin.text and 'name="question"' not in admin.text  # no agent sign-in for the Admin


def test_a_refused_file_is_shown_and_written_to_the_audit_log(application):
    client, model = agent_page(application)
    with client:
        sign_in(client)
        page = submit(client, file_name="X2_program_file.py")
        assert "Only PDF, JPEG and PNG invoices can be read" in page.text and model.received == []
    with database_session() as session:
        steps = [(event.agent_name, event.action, event.outcome) for event in session.scalars(
            select(AuditEvent).where(AuditEvent.run_id == run_id_of(page), AuditEvent.event_type == "agent_step"))]
    assert steps == [("supervisor", "file refused", "refused")]


# --------------------------------------------------------------------------- human approval (L-2, AC5)

def test_nothing_is_sent_until_the_person_clicks_send(application):
    client, _ = agent_page(application, reading_json(SCENARIO["S7_qty_short_vs_grn"]), EXPLANATION,
                           reading_json(SCENARIO["S1_clean_match"]))
    with client:
        sign_in(client)
        shown = submit(client, file_name="S7_qty_short_vs_grn.pdf")
        run_id = run_id_of(shown)
        assert "On hold" in shown.text and "Send for approval" in shown.text and "Discard" in shown.text
        assert "ap-policy.pdf §AP-4.2" in shown.text and "20 boxes of nuts have not arrived yet." in shown.text
        assert "ap-policy.pdf §AP-5.1" in shown.text  # each check shows its own citations
        assert "₹42,000.00" in shown.text and "₹63,956.00" in shown.text  # amounts in Indian format
        assert requests_of(run_id) == []  # a proposal is only shown
        sent = client.post(f"/runs/{run_id}/send", data={"csrf": csrf(shown.text)})
        [request] = requests_of(run_id)
        assert f"Request #{request.id} sent" in sent.text and f"/approvals/{request.id}" in sent.text
        assert (request.status, request.requested_via_channel, request.agent_name) == ("pending", "agent", "supervisor")
        assert "Send for approval" not in sent.text  # sent once only
        client.post(f"/runs/{run_id}/send", data={"csrf": csrf(shown.text)})  # a second click changes nothing
        assert len(requests_of(run_id)) == 1

        other = submit(client, file_name="S1_clean_match.pdf")
        discarded = client.post(f"/runs/{run_id_of(other)}/discard", data={"csrf": csrf(other.text)})
        assert "Discarded" in discarded.text and requests_of(run_id_of(other)) == []
        assert client.get(f"/runs/{run_id_of(other)}").status_code == 404


def test_agent_sent_invoice_needs_a_manager_to_approve_for_payment(application):
    client, _ = agent_page(application, reading_json(SCENARIO["S1_clean_match"]))
    with client:
        sign_in(client)
        shown = submit(client, file_name="S1_clean_match.pdf")
        assert "Ready for approval" in shown.text
        client.post(f"/runs/{run_id_of(shown)}/send", data={"csrf": csrf(shown.text)})
    [request] = requests_of(run_id_of(shown))
    with database_session() as session:
        agent_key = users_and_api_keys.issue_agent_key(session, "asha.rao", DEMO_PASSWORD)[1]
    refused = TestClient(application).post(f"/api/v1/requests/{request.id}/approve", json={"note": "agent"},
                                           headers={"Authorization": f"Bearer {agent_key}"})
    assert refused.status_code == 403
    with database_session() as session:  # a second Analyst records it on the screens (maker-checker)
        change_requests.decide_request(session, acting(session, "vikram.joshi"), request.id, approve=True)
    with database_session() as session:
        invoice = session.scalar(select(Invoice).where(Invoice.invoice_number == "BOS-INV-2041"))
        with pytest.raises(NotAllowed):
            invoice_approvals.approve_invoice(session, acting(session, "asha.rao"), invoice.id)
    with database_session() as session:
        invoice = session.scalar(select(Invoice).where(Invoice.invoice_number == "BOS-INV-2041"))
        assert invoice_approvals.approve_invoice(session, acting(session, "ravi.shah"), invoice.id)["status"] == "approved"
    with database_session() as session:
        approvals = list(session.scalars(select(AuditEvent).where(AuditEvent.event_type == "invoice_approved",
                                                                  AuditEvent.target_reference == "BOS-INV-2041")))
        assert [event.actor_role for event in approvals] == ["Manager"]


# --------------------------------------------------------------------------- safety of the page itself

def test_forms_need_the_csrf_token_and_the_key_never_reaches_the_browser(application):
    client, model = agent_page(application)
    with client:
        cookie_rules = client.get("/sign-in").headers["set-cookie"].lower()
        assert "httponly" in cookie_rules and "samesite=strict" in cookie_rules
        page = sign_in(client)
        forged = client.post("/runs", data={"question": "Which suppliers are blocked?"},
                             files={"invoice": ("", b"", "application/octet-stream")})
        assert forged.status_code == 403 and model.received == []
        keys = [person["agent_key"] for person in client.app.state.signed_in.values()]
        cookie = client.cookies.get("agent_session")
        assert keys and cookie
        decoded = base64.b64decode(cookie.split(".")[0] + "==").decode(errors="ignore")
        assert not any(key in page.text or key in decoded for key in keys)
        out = client.post("/sign-out", data={"csrf": csrf(client.get("/").text)})
        assert "Signed out" in out.text and client.app.state.signed_in == {}
        ended = TestClient(application).get("/api/v1/me", headers={"Authorization": f"Bearer {keys[0]}"})
        assert ended.status_code == 401  # the agent key ended with the sign-out


def test_amounts_are_shown_the_indian_way():
    from procure_to_pay_agent.agent_app import rupees

    assert [rupees(a) for a in ("540891.94", "98412.00", "420", "0.5", "12345678.9", None)] == \
        ["₹5,40,891.94", "₹98,412.00", "₹420.00", "₹0.50", "₹1,23,45,678.90", ""]
