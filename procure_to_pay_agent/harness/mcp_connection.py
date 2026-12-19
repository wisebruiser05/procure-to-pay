"""mcp_connection.py - the agent's only way into the company: the Procure-to-Pay MCP server.

Each call goes out with the MCP key, the person logged in on the agent page (so the application applies
exactly their role), the agent channel, the name of the agent making it, and the run id (so the audit
log shows one run as one story). Answers
come back as data; the MCP server's two kinds of failure become problems a person can read:

    REFUSED: ...   the person's role may not do this         -> ToolRefused
    ERROR: ...     a rule, a missing record, a system fault   -> ToolFailed
    (no answer)    the MCP server cannot be reached           -> ToolFailed, with what to check
"""

import json
from collections.abc import Callable

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from procure_to_pay_agent.harness.run_limits import RunBudget
from procure_to_pay_agent.problems import AgentProblem, ToolFailed, ToolRefused

SECONDS_PER_CALL = 10


def default_http_client(headers: dict) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(headers=headers, timeout=SECONDS_PER_CALL)


class CompanySystem:
    def __init__(self, mcp_url: str, mcp_key: str, acting_as: str, run_id: str, budget: RunBudget,
                 http_client_factory: Callable[[dict], httpx2.AsyncClient] = default_http_client):
        self.mcp_url, self.mcp_key, self.acting_as, self.run_id, self.budget = mcp_url, mcp_key, acting_as, run_id, budget
        self.http_client_factory = http_client_factory

    def headers(self, agent: str | None = None) -> dict:
        sent = {"Authorization": f"Bearer {self.mcp_key}", "X-Acting-As": self.acting_as, "X-Channel": "agent",
                "X-Run-Id": self.run_id}
        return sent | ({"X-Agent-Name": agent} if agent else {})

    async def tool_list(self, names) -> list[dict]:
        """The MCP server's own descriptions of the named tools, in the form models expect for tool use.
        Only these are offered, so a model can never even ask for any other tool."""
        try:
            async with Client(streamable_http_client(self.mcp_url, http_client=self.http_client_factory(
                    self.headers()))) as client:
                tools = (await client.list_tools()).tools
        except Exception:
            raise ToolFailed(f"Could not reach the Procure-to-Pay MCP server at {self.mcp_url}. "
                             "Check that 'docker compose up' is running.") from None
        return [{"type": "function", "function": {"name": tool.name, "description": tool.description or "",
                                                  "parameters": tool.input_schema}}
                for tool in tools if tool.name in names]

    async def call(self, agent: str, tool: str, arguments: dict):
        """One MCP tool call on behalf of `agent`. Returns the answer as data (usually a dict)."""
        self.budget.check_time()
        headers = self.headers(agent)
        try:
            async with Client(streamable_http_client(self.mcp_url, http_client=self.http_client_factory(headers))) as client:
                result = await client.call_tool(tool, arguments)
        except AgentProblem:
            raise
        except Exception:  # connection refused, timeout, broken stream: all mean "cannot reach it"
            raise ToolFailed(f"Could not reach the Procure-to-Pay MCP server at {self.mcp_url}. "
                             "Check that 'docker compose up' is running.") from None
        text = result.content[0].text if result.content else ""
        if result.is_error:
            if text.startswith("REFUSED:"):
                raise ToolRefused(text.removeprefix("REFUSED:").strip())
            raise ToolFailed(text.removeprefix("ERROR:").strip() or f"The tool {tool} failed.")
        try:
            return json.loads(text)
        except ValueError:
            return {"text": text}
