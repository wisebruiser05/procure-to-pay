"""routes_sign_in.py - the agent page's login check:  POST /api/v1/sign-in   (page key only)

The agent page sends the username and password a person typed; the system answers with the person
(code, name, role) or "Wrong username or password.". Every try is written to the audit log, with the
username masked and the password never stored.
"""

from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

from procure_to_pay.audit import audit_log
from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import Channel
from procure_to_pay.rest_api.api_authentication import PAGE_KEY, bearer_key, which_key
from procure_to_pay.rest_api.json_answers import answer
from procure_to_pay.services.access_control import Actor
from procure_to_pay.services.errors import NotAllowed
from procure_to_pay.services.sign_in import check_sign_in

router = APIRouter()


class SignIn(BaseModel):
    username: str = Field("", max_length=200)
    password: str = Field("", max_length=200)


@router.post("/sign-in", tags=["people"], summary="Check a person's username and password (agent page only)")
def sign_in(sent: SignIn, request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer_key)):
    request.state.channel = Channel.PAGE
    if which_key(credentials.credentials if credentials else None) != PAGE_KEY:
        raise NotAllowed("Only the agent page may sign people in.")
    try:
        with database_session() as session:
            user = check_sign_in(session, sent.username, sent.password)
            person = {"employee_code": user.employee_code, "full_name": user.full_name, "role": user.role,
                      "job_title": user.job_title}
            audit_log.record(session, Actor.from_user(user), "sign_in", "sign in", details={"username": sent.username})
    except NotAllowed as refusal:
        audit_log.record_separately(None, "sign_in", "sign in", outcome="refused", channel=Channel.PAGE,
                                    details={"username": sent.username[:60], "reason": str(refusal)})
        raise
    return answer(person)
