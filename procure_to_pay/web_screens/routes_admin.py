"""routes_admin.py - the Admin's screen: people's accounts and the API keys programs use.

A new password or API key is shown exactly once, on the page right after it is made, and never
stored anywhere it could be read back (only a scrambled hash is kept). The page is marked
"do not cache", so the browser's back button cannot show it again.
"""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import Role
from procure_to_pay.rest_api.api_authentication import database_work
from procure_to_pay.services import users_and_api_keys
from procure_to_pay.services.access_control import Actor
from procure_to_pay.services.errors import BusinessRuleError, NotAllowed
from procure_to_pay.web_screens.page_rendering import flash, go_to, render
from procure_to_pay.web_screens.signed_in_person import signed_in_person, submitted_form

router = APIRouter(include_in_schema=False)


def admin_page(request: Request, actor: Actor, session: Session, secret: dict | None = None,
               problem: str | None = None, values: dict | None = None, status_code: int = 200):
    people = users_and_api_keys.list_users(session, actor)
    names = {person.id: person for person in people}
    response = render(request, actor, "admin_users.html", status_code=status_code, page_title="Users & API keys",
                      page_subtitle="Who can sign in, with which role, and which programs may act for them",
                      people=people, keys=users_and_api_keys.list_api_keys(session, actor), names=names,
                      roles=list(Role), secret=secret, problem=problem, values=values or {})
    if secret:
        response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/admin/users")
def show_admin(request: Request, actor: Actor = Depends(signed_in_person), session: Session = Depends(database_work)):
    return admin_page(request, actor, session)


@router.post("/admin/users")
async def create_account(request: Request, actor: Actor = Depends(signed_in_person),
                         session: Session = Depends(database_work)):
    form = await submitted_form(request)
    try:
        user, password = users_and_api_keys.create_user(
            session, actor, full_name=str(form.get("full_name") or ""), username=str(form.get("username") or ""),
            role=str(form.get("role") or ""), job_title=str(form.get("job_title") or ""),
            email=str(form.get("email") or ""))
        session.commit()
    except (BusinessRuleError, NotAllowed) as problem:
        session.rollback()
        return admin_page(request, actor, session, problem=str(problem), values=form, status_code=422)
    return admin_page(request, actor, session, secret={
        "what": f"Temporary password for {user.full_name} ({user.username}, {user.role})", "value": password,
        "advice": "Give it to them in person or by phone. Ask them to change it after signing in (top right menu)."})


@router.post("/admin/users/{user_id}/{action}")
async def change_account(user_id: int, action: str, request: Request, actor: Actor = Depends(signed_in_person),
                         session: Session = Depends(database_work)):
    await submitted_form(request)
    try:
        if action == "reset-password":
            password = users_and_api_keys.reset_password(session, actor, user_id)
            session.commit()
            name = users_and_api_keys.existing_user(session, user_id).full_name
            return admin_page(request, actor, session, secret={
                "what": f"New temporary password for {name}", "value": password,
                "advice": "Their old password no longer works. Their API keys are not affected."})
        if action in ("activate", "deactivate"):
            user = users_and_api_keys.set_user_active(session, actor, user_id, action == "activate")
            session.commit()
            flash(request, f"{user.full_name} is now {'active' if user.is_active else 'deactivated'}." +
                  ("" if user.is_active else " They cannot sign in, and their API keys stop working."))
    except (BusinessRuleError, NotAllowed) as problem:
        session.rollback()
        flash(request, str(problem), "error")
    return go_to("/admin/users")


@router.post("/admin/api-keys")
async def create_key(request: Request, actor: Actor = Depends(signed_in_person), session: Session = Depends(database_work)):
    form = await submitted_form(request)
    try:
        api_key, full_key = users_and_api_keys.create_api_key(session, actor, int(form.get("user_id") or 0),
                                                              str(form.get("label") or ""))
        session.commit()
    except (BusinessRuleError, NotAllowed, ValueError) as problem:
        session.rollback()
        return admin_page(request, actor, session, problem=str(problem), values=form, status_code=422)
    owner = api_key.user
    return admin_page(request, actor, session, secret={
        "what": f"API key “{api_key.label}” for {owner.full_name} ({owner.role})", "value": full_key,
        "advice": "Put it in the program's settings (for example the MCP client's Authorization header). It acts "
                  f"with {owner.full_name}'s role and can ask for changes, but never approve them."})


@router.post("/admin/api-keys/{api_key_id}/revoke")
async def revoke_key(api_key_id: int, request: Request, actor: Actor = Depends(signed_in_person)):
    await submitted_form(request)
    try:
        with database_session() as session:
            api_key = users_and_api_keys.revoke_api_key(session, actor, api_key_id)
            flash(request, f"Key “{api_key.label}” revoked. Programs using it are refused from now on.")
    except (BusinessRuleError, NotAllowed) as problem:
        flash(request, str(problem), "error")
    return go_to("/admin/users#keys")
