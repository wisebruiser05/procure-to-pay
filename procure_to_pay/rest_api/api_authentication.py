"""api_authentication.py - who is calling the REST API.

Every call must carry the caller's personal API key (made by the Admin, shown once):

    Authorization: Bearer p2p_...

The key says WHO the program acts for, and so which role and permissions it has: exactly those of
its owner, never more. Three optional headers say what kind of program it is:

    X-Channel:     api (default) | mcp | agent   - never "screen": a key is never a person on screen
    X-Agent-Name:  e.g. claude-code, intake-agent  - which AI agent, if any
    X-Run-Id:      e.g. run-2026-12-19-0007         - ties every call of one agent run together

All three go into the audit log with every call.
"""

import re
from collections.abc import Iterator

from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from procure_to_pay.database.connection import database_session, get_session_factory
from procure_to_pay.database.tables import Channel
from procure_to_pay.services.access_control import Actor
from procure_to_pay.services.errors import BusinessRuleError, NotAllowed
from procure_to_pay.services.users_and_api_keys import AgentChannelRefused, actor_for_api_key

PROGRAM_CHANNELS = (Channel.API, Channel.MCP, Channel.AGENT)
SAFE_LABEL = re.compile(r"^[A-Za-z0-9._:\-]{1,64}$")

bearer_key = HTTPBearer(auto_error=False, scheme_name="API key",
                        description="Your personal API key (p2p_...), made by the Admin on the Users & API keys screen.")


class MissingOrInvalidKey(NotAllowed):
    """No key, or a key that is unknown, revoked, or belongs to a deactivated person (answered with 401)."""


def _label(value: str | None, header: str, longest: int) -> str | None:
    if value is None or not value.strip():
        return None
    value = value.strip()
    if len(value) > longest or not SAFE_LABEL.match(value):
        raise BusinessRuleError(f"{header} may only use letters, digits and . _ : - (at most {longest} characters).")
    return value


def api_caller(request: Request,
               credentials: HTTPAuthorizationCredentials | None = Depends(bearer_key),
               x_channel: str | None = Header(None, description="api (default), mcp or agent"),
               x_agent_name: str | None = Header(None, description="Which AI agent is calling, if any"),
               x_run_id: str | None = Header(None, description="The agent run this call belongs to")) -> Actor:
    """The person (and program) behind this call. Stored on the request for the audit line."""
    channel = (x_channel or Channel.API).strip().lower()
    request.state.channel = channel if channel in PROGRAM_CHANNELS else Channel.API
    if channel not in PROGRAM_CHANNELS:
        raise BusinessRuleError(f"X-Channel must be one of: {', '.join(PROGRAM_CHANNELS)}.")
    agent_name = _label(x_agent_name, "X-Agent-Name", 60)
    run_id = _label(x_run_id, "X-Run-Id", 64)
    with database_session() as session:  # its own short piece of work: marks the key as used
        try:
            actor = actor_for_api_key(session, credentials.credentials if credentials else None, channel,
                                      agent_name, run_id)
        except AgentChannelRefused:
            raise  # a valid key asking for a channel it may not use: 403, not 401
        except NotAllowed as refusal:
            raise MissingOrInvalidKey(str(refusal)) from None
    request.state.actor = actor
    request.state.channel = actor.channel  # an agent key is recorded as 'agent', even when it came through MCP
    return actor


def database_work() -> Iterator[Session]:
    """One database session per call. Changes are saved only when an endpoint calls commit()
    itself, before it answers; anything else is undone when the call ends."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.rollback()
        session.close()
