"""run_mcp_server.py - starts the Procure-to-Pay MCP server, over HTTP (default) or stdio (--stdio).

HTTP  (Claude Code, VS Code, our AP agents): http://<host>:8100/mcp. Every caller sends the MCP key
      ("Authorization: Bearer <PROCURE_TO_PAY_MCP_KEY>") and the person it acts for ("X-Acting-As:
      EMP-102"). The server adds nothing of its own over HTTP, so a caller without the key is refused.
stdio (Claude Desktop, or a local process): both come from the settings below.

Settings (environment variables):
  PROCURE_TO_PAY_API_URL             where the Procure-to-Pay system answers (default http://localhost:8000)
  PROCURE_TO_PAY_MCP_KEY             stdio only: the MCP server's key (the same one as in .env)
  PROCURE_TO_PAY_ACTING_AS           stdio only: the person to act for, e.g. EMP-102 (an Analyst)
  PROCURE_TO_PAY_AGENT_NAME          stdio only: the tool's name for the case history, e.g. claude-desktop
  PROCURE_TO_PAY_MCP_PORT            HTTP port (default 8100)
  PROCURE_TO_PAY_MCP_ALLOWED_HOSTS   extra Host names allowed to reach the HTTP server, comma separated
"""

import argparse
import logging
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass

import httpx
import uvicorn
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from procure_to_pay_mcp.mcp_tools import build_mcp_server

# Host names that may reach the HTTP server: this computer, and the server's name inside Docker
# Compose (how the AP agents reach it). Anything else is turned away, so that a web page in a
# browser cannot talk to the server through a look-alike address (DNS rebinding).
ALWAYS_ALLOWED_HOSTS = ["localhost:*", "127.0.0.1:*", "[::1]:*", "procure-to-pay-mcp:*"]


@dataclass(frozen=True)
class McpServerSettings:
    api_url: str
    stdio_key: str | None
    stdio_acting_as: str | None
    stdio_agent_name: str | None
    port: int
    allowed_hosts: list[str]

    @classmethod
    def from_environment(cls, environment: Mapping[str, str] = os.environ) -> "McpServerSettings":
        extra_hosts = [host.strip() for host in environment.get("PROCURE_TO_PAY_MCP_ALLOWED_HOSTS", "").split(",")
                       if host.strip()]
        return cls(api_url=environment.get("PROCURE_TO_PAY_API_URL", "http://localhost:8000").rstrip("/"),
                   stdio_key=environment.get("PROCURE_TO_PAY_MCP_KEY") or None,
                   stdio_acting_as=environment.get("PROCURE_TO_PAY_ACTING_AS") or None,
                   stdio_agent_name=environment.get("PROCURE_TO_PAY_AGENT_NAME") or None,
                   port=int(environment.get("PROCURE_TO_PAY_MCP_PORT", "8100")),
                   allowed_hosts=ALWAYS_ALLOWED_HOSTS + extra_hosts)


async def health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "service": "procure-to-pay-mcp"})


def build_http_app(settings: McpServerSettings, http_transport: httpx.AsyncBaseTransport | None = None) -> Starlette:
    """The HTTP server: /mcp for MCP clients and /health for Docker. No server-side key over HTTP."""
    server = build_mcp_server(api_base_url=settings.api_url, http_transport=http_transport)
    allowed_origins = [f"http://{host}" for host in settings.allowed_hosts]
    app = server.streamable_http_app(
        streamable_http_path="/mcp", stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                                     allowed_hosts=settings.allowed_hosts,
                                                     allowed_origins=allowed_origins))
    app.router.routes.append(Route("/health", health, methods=["GET"]))
    return app


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m procure_to_pay_mcp",
                                     description="The Procure-to-Pay MCP server.")
    parser.add_argument("--stdio", action="store_true",
                        help="talk over standard input/output (Claude Desktop) instead of HTTP")
    chosen = parser.parse_args(arguments)
    settings = McpServerSettings.from_environment()
    # stdout belongs to the MCP conversation in stdio mode, so every message goes to stderr.
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per call is noise; the system audits every call
    if chosen.stdio:
        if not settings.stdio_key or not settings.stdio_acting_as:
            logging.warning("Set PROCURE_TO_PAY_MCP_KEY and PROCURE_TO_PAY_ACTING_AS (e.g. EMP-102): "
                            "without them the system refuses every call.")
        build_mcp_server(api_base_url=settings.api_url, stdio_key=settings.stdio_key,
                         stdio_acting_as=settings.stdio_acting_as,
                         stdio_agent_name=settings.stdio_agent_name).run("stdio")
        return
    logging.info("Procure-to-Pay MCP server: http://0.0.0.0:%s/mcp, using the system at %s",
                 settings.port, settings.api_url)
    uvicorn.run(build_http_app(settings), host="0.0.0.0", port=settings.port, log_level="info")
