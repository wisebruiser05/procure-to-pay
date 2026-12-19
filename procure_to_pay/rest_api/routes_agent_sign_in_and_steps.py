"""routes_agent_sign_in_and_steps.py - the REST doors the agent app (http://localhost:8200) uses.

  POST /agent-keys       a person signs in with their usual username and password, checked here; the answer
                         is an agent key (shown once) that acts for them, through the 'agent' channel, for
                         60 minutes
  POST /agent-keys/end   sign-out: the key stops working at once
  POST /agent-steps      the agent writes one step of a run into the audit log (agent app keys only)
"""

from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from procure_to_pay.audit import audit_log
from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import Channel
from procure_to_pay.rest_api.api_authentication import MissingOrInvalidKey, api_caller, bearer_key, database_work
from procure_to_pay.rest_api.json_answers import answer
from procure_to_pay.services import sign_in_pause, users_and_api_keys
from procure_to_pay.services.access_control import Actor
from procure_to_pay.services.errors import NotAllowed

router = APIRouter(tags=["agent app"])


class AgentSignIn(BaseModel):
    username: str = Field(..., min_length=1, max_length=60, examples=["asha.rao"])
    password: str = Field(..., min_length=1, max_length=200)


@router.post("/agent-keys", status_code=201, summary="Sign in to the agent app: an agent key for 60 minutes")
def issue_agent_key(request: Request, sign_in: AgentSignIn):
    username = sign_in.username.strip().lower()
    request.state.channel = Channel.AGENT
    if wait := sign_in_pause.paused_for(username):
        raise sign_in_pause.PausedSignIn(sign_in_pause.wait_message(wait))
    try:
        with database_session() as session:
            api_key, full_key = users_and_api_keys.issue_agent_key(session, username, sign_in.password)
            person = api_key.user
            result = {"api_key": full_key, "expires_at": api_key.expires_at,
                      "person": {"full_name": person.full_name, "employee_code": person.employee_code,
                                 "role": person.role}}
    except NotAllowed as refusal:
        if str(refusal) == users_and_api_keys.WRONG_SIGN_IN:
            sign_in_pause.note_failure(username)
            raise MissingOrInvalidKey(str(refusal)) from None
        raise
    sign_in_pause.forget_failures(username)
    return answer(result, status_code=201)


@router.post("/agent-keys/end", summary="Sign out of the agent app: the key stops working at once")
def end_agent_key(caller: Actor = Depends(api_caller),
                  credentials: HTTPAuthorizationCredentials | None = Depends(bearer_key),
                  session: Session = Depends(database_work)):
    users_and_api_keys.end_agent_key(session, caller, credentials.credentials)
    session.commit()
    return answer({"ended": True})


class AgentStep(BaseModel):
    agent: str = Field(..., pattern=r"^[a-z][a-z_-]{1,39}$", examples=["intake"])
    step: str = Field(..., min_length=1, max_length=120, examples=["read 3 pages with the vision model"])
    outcome: Literal["success", "refused", "error"] = "success"
    details: dict = Field(default_factory=dict)


@router.post("/agent-steps", status_code=201, summary="Record one step of an agent run (agent app keys only)")
def record_agent_step(step: AgentStep, caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    audit_log.record_agent_step(session, caller, step.agent, step.step, step.outcome, step.details)
    session.commit()
    return answer({"recorded": True}, status_code=201)
