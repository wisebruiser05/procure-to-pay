"""The real application and the real MCP server, both running inside a test (no network), and a way to
run a whole agent run against them. Problems are raised again outside the MCP server's start-up wrapper,
which would otherwise wrap them in an ExceptionGroup."""

from contextlib import asynccontextmanager

import anyio
import httpx
import httpx2

from procure_to_pay.database.connection import database_session
from procure_to_pay.services import users_and_api_keys
from procure_to_pay_agent.harness.mcp_connection import CompanySystem
from procure_to_pay_agent.harness.run_limits import RunBudget, RunLimits
from procure_to_pay_mcp.run_mcp_server import McpServerSettings, build_http_app
from tests.procure_to_pay.conftest import DEMO_PASSWORD


def agent_key_for(username: str) -> str:
    with database_session() as session:
        return users_and_api_keys.issue_agent_key(session, username, DEMO_PASSWORD)[1]


@asynccontextmanager
async def company_in_process(application, username: str, run_id: str, budget: RunBudget | None = None):
    mcp_app = build_http_app(McpServerSettings.from_environment({"PROCURE_TO_PAY_API_URL": "http://procure-to-pay"}),
                             http_transport=httpx.ASGITransport(app=application))

    def in_process(headers: dict):
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=mcp_app), base_url="http://localhost:8100",
                                  headers=headers, timeout=30)

    async with mcp_app.router.lifespan_context(mcp_app):
        yield CompanySystem("http://localhost:8100/mcp", agent_key_for(username), run_id,
                            budget or RunBudget(RunLimits()), http_client_factory=in_process)


def run_with_company(application, username: str, run_id: str, work, budget: RunBudget | None = None):
    """work(company) is an async function; its answer (or its problem) comes back here."""
    async def go():
        async with company_in_process(application, username, run_id, budget) as company:
            try:
                return await work(company), None
            except Exception as problem:
                return None, problem
    answer, problem = anyio.run(go)
    if problem:
        raise problem
    return answer
