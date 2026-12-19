"""api_authentication.py - who is calling the REST API, and for whom.

There are no passwords in the Level 3 version. Exactly two programs may call the API, each with its
own key from .env:

    Authorization: Bearer <PROCURE_TO_PAY_MCP_KEY>    the MCP server: look-ups and requests
    Authorization: Bearer <PROCURE_TO_PAY_PAGE_KEY>   the agent page: also approve/reject, the audit
                                                      log, and recording the agent's steps

Every call also says which person it acts for: the person logged in on the agent page, or the person
an MCP client names (its X-Acting-As header, or the MCP server's PROCURE_TO_PAY_ACTING_AS setting):

    X-Acting-As:   EMP-102          - the person; their role decides what is allowed

Three optional headers say what kind of program it is; all go into the audit log:

    X-Channel:     mcp | agent | page - the MCP key may use mcp or agent, the page key page or agent
    X-Agent-Name:  e.g. claude-code, intake  - which AI agent, if any
    X-Run-Id:      e.g. run-20261219-0007    - ties every call of one agent run together
"""

import re
import secrets
from collections.abc import Iterator

from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from procure_to_pay.database.connection import database_session, get_session_factory
from procure_to_pay.database.tables import Channel
from procure_to_pay.services.access_control import Actor
from procure_to_pay.services.errors import BusinessRuleError, NotAllowed
from procure_to_pay.services.people import actor_for
from procure_to_pay.settings import get_settings

MCP_KEY, PAGE_KEY = "mcp", "page"
CHANNELS_FOR_KEY = {MCP_KEY: (Channel.MCP, Channel.AGENT), PAGE_KEY: (Channel.PAGE, Channel.AGENT)}
SAFE_LABEL = re.compile(r"^[A-Za-z0-9._:\-]{1,64}$")

bearer_key = HTTPBearer(auto_error=False, scheme_name="Program key",
                        description="PROCURE_TO_PAY_MCP_KEY or PROCURE_TO_PAY_PAGE_KEY from .env.")


class MissingOrInvalidKey(NotAllowed):
    """No key, or not one of the two keys (answered with 401)."""


def which_key(presented: str | None) -> str:
    """'mcp' or 'page'. Compared in constant time, so the answer time gives nothing away."""
    settings = get_settings()
    presented_bytes = (presented or "").encode()
    for kind, key in ((MCP_KEY, settings.mcp_key), (PAGE_KEY, settings.page_key)):
        if key and secrets.compare_digest(presented_bytes, key.encode()):
            return kind
    raise MissingOrInvalidKey("Send the MCP server's or the agent page's key: Authorization: Bearer <key>.")


def _label(value: str | None, header: str, longest: int) -> str | None:
    if value is None or not value.strip():
        return None
    value = value.strip()
    if len(value) > longest or not SAFE_LABEL.match(value):
        raise BusinessRuleError(f"{header} may only use letters, digits and . _ : - (at most {longest} characters).")
    return value


def api_caller(request: Request,
               credentials: HTTPAuthorizationCredentials | None = Depends(bearer_key),
               x_acting_as: str | None = Header(None, description="The person acting, e.g. EMP-102"),
               x_channel: str | None = Header(None, description="mcp, agent or page"),
               x_agent_name: str | None = Header(None, description="Which AI agent is calling, if any"),
               x_run_id: str | None = Header(None, description="The agent run this call belongs to")) -> Actor:
    """The person (and program) behind this call. Stored on the request for the audit line."""
    key = which_key(credentials.credentials if credentials else None)
    allowed = CHANNELS_FOR_KEY[key]
    channel = (x_channel or allowed[0]).strip().lower()
    request.state.channel = allowed[0]
    if channel not in allowed:
        raise NotAllowed(f"The {key} key may only call as: {', '.join(allowed)}.")
    request.state.channel = channel
    request.state.key = key
    agent_name = _label(x_agent_name, "X-Agent-Name", 60)
    run_id = _label(x_run_id, "X-Run-Id", 64)
    with database_session() as session:
        actor = actor_for(session, x_acting_as, channel, agent_name, run_id)
    request.state.actor = actor
    return actor


def page_caller(request: Request, caller: Actor = Depends(api_caller)) -> Actor:
    """Only the agent page's key: approving, rejecting, the audit log, agent steps."""
    if request.state.key != PAGE_KEY:
        raise NotAllowed("Only the agent page may do this. The MCP server, and so every AI agent, can look up "
                         "and ask, never approve (ap-policy.pdf §AP-2.3).")
    return caller


def database_work() -> Iterator[Session]:
    """One database session per call. Changes are saved only when an endpoint calls commit()
    itself, before it answers; anything else is undone when the call ends."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.rollback()
        session.close()
