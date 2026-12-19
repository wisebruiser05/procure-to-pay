"""run_mcp_server.py - starts the Procure-to-Pay MCP server, over HTTP (default) or stdio (--stdio).

HTTP  (Claude Code, VS Code, our AP agents): http://<host>:8100/mcp. Every caller sends their OWN key
      in "Authorization: Bearer p2p_..."; the server never adds a key of its own, so a caller without
      one is refused by the system.
stdio (Claude Desktop, or a local process): the key comes from PROCURE_TO_PAY_API_KEY.

Settings (environment variables):
  PROCURE_TO_PAY_API_URL             where the Procure-to-Pay system answers (default http://localhost:8000)
  PROCURE_TO_PAY_API_KEY             stdio only: the person's API key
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
    stdio_api_key: str | None
    port: int
    allowed_hosts: list[str]

    @classmethod
    def from_environment(cls, environment: Mapping[str, str] = os.environ) -> "McpServerSettings":
        extra_hosts = [host.strip() for host in environment.get("PROCURE_TO_PAY_MCP_ALLOWED_HOSTS", "").split(",")
                       if host.strip()]
        return cls(api_url=environment.get("PROCURE_TO_PAY_API_URL", "http://localhost:8000").rstrip("/"),
                   stdio_api_key=environment.get("PROCURE_TO_PAY_API_KEY") or None,
                   port=int(environment.get("PROCURE_TO_PAY_MCP_PORT", "8100")),
                   allowed_hosts=ALWAYS_ALLOWED_HOSTS + extra_hosts)


async def health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "service": "procure-to-pay-mcp"})


def build_http_app(settings: McpServerSettings, http_transport: httpx.AsyncBaseTransport | None = None) -> Starlette:
    """The HTTP server: /mcp for MCP clients and /health for Docker. No server-side key over HTTP."""
    server = build_mcp_server(api_base_url=settings.api_url, stdio_api_key=None, http_transport=http_transport)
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
        if not settings.stdio_api_key:
            logging.warning("PROCURE_TO_PAY_API_KEY is not set: the system will refuse every call. "
                            "Ask the Admin for a personal API key.")
        build_mcp_server(api_base_url=settings.api_url, stdio_api_key=settings.stdio_api_key).run("stdio")
        return
    logging.info("Procure-to-Pay MCP server: http://0.0.0.0:%s/mcp, using the system at %s",
                 settings.port, settings.api_url)
    uvicorn.run(build_http_app(settings), host="0.0.0.0", port=settings.port, log_level="info")
