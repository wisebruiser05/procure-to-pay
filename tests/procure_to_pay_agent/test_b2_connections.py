"""Phase B2: the agent's two connections to the company, tested against the real application and the
real MCP server, both running inside the test (no network, the throw-away test database):

  * ApplicationStepRecorder writes the agent's steps into the audit log;
  * CompanySystem calls MCP tools with the person's agent key and turns REFUSED/ERROR into clear problems.
"""

import anyio
import httpx
import pytest

from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import AuditEvent
from procure_to_pay.main import create_application
from procure_to_pay.services import users_and_api_keys
from procure_to_pay_agent.harness.audit_steps import ApplicationStepRecorder
from procure_to_pay_agent.harness.mcp_connection import CompanySystem
from procure_to_pay_agent.harness.run_limits import RunBudget, RunLimits
from procure_to_pay_agent.problems import ToolFailed, ToolRefused
from tests.procure_to_pay.conftest import DEMO_PASSWORD


@pytest.fixture(scope="module")
def application(company_loaded):
    return create_application()


def agent_key_for(username: str) -> str:
    with database_session() as session:
        return users_and_api_keys.issue_agent_key(session, username, DEMO_PASSWORD)[1]


def run_steps(run_id: str) -> list[tuple]:
    with database_session() as session:
        return [(event.event_type, event.agent_name, event.action, event.channel)
                for event in session.query(AuditEvent).filter(AuditEvent.run_id == run_id).order_by(AuditEvent.id)]


def test_step_recorder_posts_to_the_application(application):
    recorder = ApplicationStepRecorder("http://procure-to-pay", agent_key_for("asha.rao"), "run-b2-recorder",
                                       transport=httpx.ASGITransport(app=application))
    anyio.run(lambda: recorder.record("intake", "read 1 page from the PDF text", details={"pages": 1}))
    assert run_steps("run-b2-recorder") == [("agent_step", "intake", "read 1 page from the PDF text", "agent")]
    assert recorder.steps[0]["step"] == "read 1 page from the PDF text"  # kept for the page too


def through_mcp(application, username: str, tool: str, arguments: dict, run_id: str = "run-b2-mcp"):
    """The agent's CompanySystem, talking to the real MCP server, which talks to the real application."""
    import httpx2

    from procure_to_pay_mcp.run_mcp_server import McpServerSettings, build_http_app

    mcp_app = build_http_app(McpServerSettings.from_environment({"PROCURE_TO_PAY_API_URL": "http://procure-to-pay"}),
                             http_transport=httpx.ASGITransport(app=application))

    def in_process(headers: dict):
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=mcp_app), base_url="http://localhost:8100",
                                  headers=headers, timeout=10)

    company = CompanySystem("http://localhost:8100/mcp", agent_key_for(username), run_id,
                            RunBudget(RunLimits()), http_client_factory=in_process)

    async def go():
        async with mcp_app.router.lifespan_context(mcp_app):
            try:
                return await company.call("matching", tool, arguments), None
            except Exception as problem:  # raised again outside the server's task group, which would wrap it
                return None, problem
    answer, problem = anyio.run(go)
    if problem:
        raise problem
    return answer


def test_mcp_answers_come_back_as_data(application):
    order = through_mcp(application, "asha.rao", "get_purchase_order", {"po_number": "PO-1006"}, run_id="run-b2-data")
    assert order["po_number"] == "PO-1006" and order["lines"]
    assert ("api_call", "matching", "GET /api/v1/purchase-orders/{po_number}", "agent") in run_steps("run-b2-data")


def test_mcp_refusals_and_errors_are_clear(application):
    with pytest.raises(ToolRefused, match="may not"):
        through_mcp(application, "asha.rao", "request_new_supplier", {"supplier": {}, "reason": "test"})
    with pytest.raises(ToolFailed, match="PO-9999"):
        through_mcp(application, "asha.rao", "get_purchase_order", {"po_number": "PO-9999"})


def test_mcp_down_gives_a_clear_message():
    company = CompanySystem("http://127.0.0.1:9/mcp", "p2p_not-used", "run-b2-down", RunBudget(RunLimits()))
    with pytest.raises(ToolFailed, match="Could not reach the Procure-to-Pay MCP server"):
        anyio.run(lambda: company.call("matching", "who_am_i", {}))
