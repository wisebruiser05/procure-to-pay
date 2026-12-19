"""routes_sign_in_and_account.py - signing in and out, and changing one's own password.

Five wrong passwords for the same username within ten minutes pause sign-in for that username for
ten minutes, so passwords cannot be guessed by trying thousands of them.
"""

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select

from procure_to_pay.audit import audit_log
from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import Channel, User
from procure_to_pay.seed_data import company_data
from procure_to_pay.services import sign_in_pause, users_and_api_keys
from procure_to_pay.services.access_control import Actor
from procure_to_pay.services.errors import BusinessRuleError, NotAllowed
from procure_to_pay.web_screens.page_rendering import flash, go_to, render
from procure_to_pay.web_screens.signed_in_person import (
    end_session,
    safe_return_address,
    signed_in_person,
    start_session,
    submitted_form,
)

router = APIRouter()


def demo_people() -> list[dict]:
    with database_session() as session:
        known = {user.username: user for user in session.scalars(select(User).where(User.is_active))}
    return [{"username": person["username"], "full_name": person["full_name"], "role": person["role"]}
            for person in company_data.USERS if person["username"] in known]




def sign_in_page(request: Request, problem: str | None = None, username: str = "", return_to: str = "/",
                 status_code: int = 200):
    return render(request, None, "sign_in.html", status_code=status_code, problem=problem, username=username,
                  return_to=return_to, demo_people=demo_people())


@router.get("/sign-in", include_in_schema=False)
def show_sign_in(request: Request):
    if request.session.get("user_id"):
        return go_to("/")
    return sign_in_page(request, return_to=safe_return_address(request.query_params.get("next")))


@router.post("/sign-in", include_in_schema=False)
async def do_sign_in(request: Request):
    try:
        form = await submitted_form(request)
    except NotAllowed as problem:
        return sign_in_page(request, str(problem), status_code=400)
    username = str(form.get("username", "")).strip().lower()[:60]
    return_to = safe_return_address(form.get("next"))
    if wait := sign_in_pause.paused_for(username):
        audit_log.record_separately(None, "sign_in", "sign in", outcome="refused", channel=Channel.SCREEN,
                                    details={"username": username, "reason": "paused after repeated failures"})
        return sign_in_page(request, sign_in_pause.wait_message(wait), username, return_to, status_code=429)
    try:
        with database_session() as session:
            user = users_and_api_keys.sign_in(session, username, str(form.get("password", "")))
    except NotAllowed as problem:
        sign_in_pause.note_failure(username)
        return sign_in_page(request, str(problem), username, return_to, status_code=401)
    sign_in_pause.forget_failures(username)
    start_session(request, user)
    flash(request, f"Welcome, {user.full_name.split()[0]}.", "success")
    return go_to(return_to)


@router.post("/sign-out", include_in_schema=False)
async def do_sign_out(request: Request, actor: Actor = Depends(signed_in_person)):
    await submitted_form(request)
    audit_log.record_separately(actor, "sign_in", "sign out")
    end_session(request)
    request.session["flash"] = [["info", "You are signed out."]]
    return go_to("/sign-in")


PASSWORD_FIELDS = [
    {"name": "current_password", "label": "Current password", "type": "password", "required": True, "wide": True},
    {"name": "new_password", "label": "New password", "type": "password", "required": True,
     "help": f"At least {users_and_api_keys.MINIMUM_PASSWORD_LENGTH} characters, with letters and digits."},
    {"name": "repeat_password", "label": "New password again", "type": "password", "required": True},
]


def password_page(request: Request, actor: Actor, problem: str | None = None, status_code: int = 200):
    return render(request, actor, "request_form.html", status_code=status_code, page_title="Change my password",
                  page_subtitle="Only you know your password: it is stored scrambled and can never be read back.",
                  fields=PASSWORD_FIELDS, values={}, hidden={}, problem=problem, submit_label="Change password",
                  footnote="Programs and AI agents never use your password: they use an API key from the Admin.")


@router.get("/account/password", include_in_schema=False)
def show_password_form(request: Request, actor: Actor = Depends(signed_in_person)):
    return password_page(request, actor)


@router.post("/account/password", include_in_schema=False)
async def change_password(request: Request, actor: Actor = Depends(signed_in_person)):
    form = await submitted_form(request)
    if form.get("new_password") != form.get("repeat_password"):
        return password_page(request, actor, "The two new passwords are not the same.", 422)
    try:
        with database_session() as session:
            users_and_api_keys.change_own_password(session, actor, str(form.get("current_password", "")),
                                                   str(form.get("new_password", "")))
    except (NotAllowed, BusinessRuleError) as problem:
        return password_page(request, actor, str(problem), 422)
    flash(request, "Your password is changed.")
    return go_to("/")
