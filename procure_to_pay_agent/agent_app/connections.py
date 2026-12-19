"""connections.py - how the agent page reaches the application, the MCP server and the models.

The real app uses the network and the models from .env. The tests hand in the application and the MCP
server running inside the test, and scripted models, so the very same page code is tested."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass

import httpx

from procure_to_pay_agent.harness.audit_steps import ApplicationStepRecorder
from procure_to_pay_agent.harness.mcp_connection import CompanySystem
from procure_to_pay_agent.harness.run_limits import RunBudget
from procure_to_pay_agent.model_clients import make_text_model, make_vision_model
from procure_to_pay_agent.settings import AgentSettings
from procure_to_pay_agent.speech import Transcriber, make_transcriber


@dataclass
class Connections:
    application_transport: httpx.AsyncBaseTransport | None = None  # None: the real network
    mcp_client_factory: Callable | None = None  # None: the real network
    text_model: Callable[[AgentSettings], object] = make_text_model
    vision_model: Callable[[AgentSettings], object] = make_vision_model
    transcriber: Callable[[AgentSettings], Transcriber] = make_transcriber  # Whisper: a spoken question to text
    lifespan: Callable[[], AbstractAsyncContextManager] | None = None  # something to start with the page
    first_wait_seconds: float = 3.0  # a run that finishes this fast is shown at once; else the page refreshes

    def application(self, settings: AgentSettings, acting_as: str = "") -> httpx.AsyncClient:
        """The application, called with the page key for the person logged in."""
        headers = {"Authorization": f"Bearer {settings.page_key or ''}", "X-Acting-As": acting_as, "X-Channel": "page"}
        return httpx.AsyncClient(base_url=settings.application_url, transport=self.application_transport, timeout=15,
                                 headers=headers)

    def company(self, settings: AgentSettings, acting_as: str, run_id: str, budget: RunBudget) -> CompanySystem:
        """The agents' way in: the MCP server, with the MCP key, acting for the chosen person."""
        extra = {"http_client_factory": self.mcp_client_factory} if self.mcp_client_factory else {}
        return CompanySystem(settings.mcp_url, settings.mcp_key or "", acting_as, run_id, budget, **extra)

    def recorder(self, settings: AgentSettings, acting_as: str, run_id: str) -> ApplicationStepRecorder:
        return ApplicationStepRecorder(settings.application_url, settings.page_key or "", acting_as, run_id,
                                       transport=self.application_transport)
