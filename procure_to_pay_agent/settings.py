"""settings.py - every setting of the agent, read from environment variables only (never from code).

    PROCURE_TO_PAY_API_URL   the application: people, approvals, audit log  default http://localhost:8000
    PROCURE_TO_PAY_MCP_URL   the Procure-to-Pay MCP server                  default http://localhost:8100/mcp
    PROCURE_TO_PAY_MCP_KEY   the MCP server's key: the agents look up and ask through it   no default
    PROCURE_TO_PAY_PAGE_KEY  the agent page's key: approvals, audit log, agent steps        no default
    AGENT_SESSION_SECRET_KEY   signs the agent page's session cookie     default: a new random one each start
    AGENT_TEXT_PROVIDER      groq (free plan) or lmstudio                   default groq
    AGENT_TEXT_MODEL         the thinking model                             default openai/gpt-oss-120b
    AGENT_VISION_PROVIDER    groq (free plan) or lmstudio, for scans and photos  default groq
    AGENT_VISION_MODEL       the model that reads scans and photos      default qwen/qwen3.8-27b on Groq,
                                                                       qwen2.5-vl-7b-instruct in LM Studio
    AGENT_SPEECH_MODEL       turns a spoken question into text (Groq)       default whisper-large-v3
    GROQ_API_KEY             the free Groq key (console.groq.com)           no default
    LM_STUDIO_BASE_URL       LM Studio's address                             default http://localhost:1234/v1
    AGENT_RUNS_IN_DOCKER     set by docker-compose.yml. Inside a container "localhost" is the container
                             itself, so a localhost LM Studio address becomes host.docker.internal (the
                             machine Docker runs on). An address of another computer is left alone.
"""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from procure_to_pay_agent.harness.run_limits import RunLimits

TEXT_PROVIDERS = ("groq", "lmstudio")
VISION_PROVIDERS = {"groq": "qwen/qwen3.8-27b", "lmstudio": "qwen2.5-vl-7b-instruct"}  # each with its own default
THIS_MACHINE = re.compile(r"^(https?://)(localhost|127\.0\.0\.1)(?=[:/]|$)")


@dataclass(frozen=True)
class AgentSettings:
    application_url: str = "http://localhost:8000"
    mcp_url: str = "http://localhost:8100/mcp"
    text_provider: str = "groq"
    text_model: str = "openai/gpt-oss-120b"
    vision_provider: str = "groq"
    vision_model: str = VISION_PROVIDERS["groq"]
    speech_model: str = "whisper-large-v3"
    groq_api_key: str | None = None
    mcp_key: str | None = None
    page_key: str | None = None
    lm_studio_url: str = "http://localhost:1234/v1"
    session_secret_key: str | None = None
    limits: RunLimits = field(default_factory=RunLimits)

    @classmethod
    def from_environment(cls, env: Mapping[str, str] | None = None) -> "AgentSettings":
        env = os.environ if env is None else env

        def value(name: str) -> str | None:
            text = (env.get(name) or "").strip()
            return text or None

        defaults = cls()
        provider = (value("AGENT_TEXT_PROVIDER") or defaults.text_provider).lower().replace(" ", "")
        if provider not in TEXT_PROVIDERS:
            raise ValueError(f"AGENT_TEXT_PROVIDER must be one of: {', '.join(TEXT_PROVIDERS)} (both are free).")
        vision_provider = (value("AGENT_VISION_PROVIDER") or defaults.vision_provider).lower().replace(" ", "")
        if vision_provider not in VISION_PROVIDERS:
            raise ValueError(f"AGENT_VISION_PROVIDER must be one of: {', '.join(VISION_PROVIDERS)} (both are free).")
        lm_studio_url = (value("LM_STUDIO_BASE_URL") or defaults.lm_studio_url).rstrip("/")
        if value("AGENT_RUNS_IN_DOCKER"):
            lm_studio_url = THIS_MACHINE.sub(r"\1host.docker.internal", lm_studio_url)
        return cls(
            application_url=(value("PROCURE_TO_PAY_API_URL") or defaults.application_url).rstrip("/"),
            mcp_url=(value("PROCURE_TO_PAY_MCP_URL") or defaults.mcp_url).rstrip("/"),
            text_provider=provider,
            text_model=value("AGENT_TEXT_MODEL") or defaults.text_model,
            vision_provider=vision_provider,
            vision_model=value("AGENT_VISION_MODEL") or VISION_PROVIDERS[vision_provider],
            speech_model=value("AGENT_SPEECH_MODEL") or defaults.speech_model,
            groq_api_key=value("GROQ_API_KEY"),
            mcp_key=value("PROCURE_TO_PAY_MCP_KEY"),
            page_key=value("PROCURE_TO_PAY_PAGE_KEY"),
            lm_studio_url=lm_studio_url,
            session_secret_key=value("AGENT_SESSION_SECRET_KEY"),
        )
