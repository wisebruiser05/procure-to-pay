"""signed_in_person.py - who is using the screens: sign-in, the session cookie, and form protection.

  - A person signs in with username and password (sign_in in users_and_api_keys.py checks it).
  - The browser then keeps a signed cookie holding only their user number. It cannot be forged
    without PROCURE_TO_PAY_SESSION_SECRET_KEY, which comes from .env and is never in the code.
  - After PROCURE_TO_PAY_SESSION_TIMEOUT_MINUTES without activity they are signed out.
  - Every form carries a one-per-session token (CSRF token), so another website cannot make the
    browser submit a form - such as "approve" - behind the person's back.
  - Only a person signed in here is a "person on screen": the only kind of caller that can approve.
"""

import hmac
import secrets
import time

from fastapi import Request

from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import User
from procure_to_pay.services.access_control import Actor
from procure_to_pay.services.errors import NotAllowed
from procure_to_pay.settings import get_settings

SESSION_COOKIE = "p2p_session"


class SignInNeeded(Exception):
    """Nobody is signed in (or they were signed out for inactivity): go to the sign-in page."""

    def __init__(self, return_to: str = "/", message: str | None = None):
        self.return_to, self.message = return_to, message


def start_session(request: Request, user: User) -> None:
    request.session.clear()  # a fresh session on every sign-in
    request.session.update({"user_id": user.id, "last_seen": int(time.time()), "csrf": secrets.token_urlsafe(24)})


def end_session(request: Request) -> None:
    request.session.clear()


def csrf_token(request: Request) -> str:
    if "csrf" not in request.session:
        request.session["csrf"] = secrets.token_urlsafe(24)
    return request.session["csrf"]


def signed_in_person(request: Request) -> Actor:
    """The person on the screen, or SignInNeeded. Used by every page except the sign-in page."""
    return_to = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    user_id, last_seen = request.session.get("user_id"), request.session.get("last_seen", 0)
    if not user_id:
        raise SignInNeeded(return_to)
    if time.time() - last_seen > get_settings().session_timeout_minutes * 60:
        end_session(request)
        raise SignInNeeded(return_to, "You were signed out after a period of inactivity. Please sign in again.")
    with database_session() as session:
        user = session.get(User, user_id)
        if user is None or not user.is_active:
            end_session(request)
            raise SignInNeeded("/", "Your account is no longer active. Please contact the Admin.")
        actor = Actor.from_user(user)
    request.session["last_seen"] = int(time.time())
    request.state.actor = actor
    return actor


async def submitted_form(request: Request) -> dict:
    """The submitted form, after checking its CSRF token. Repeated fields (form lines) become lists."""
    form = await request.form()
    sent = str(form.get("csrf_token") or "")
    if not sent or not hmac.compare_digest(sent, request.session.get("csrf", "")):
        raise NotAllowed("This form has expired or did not come from this system. Please reload the page and try "
                         "again.")
    values = {}
    for key in form.keys():
        found = form.getlist(key)
        values[key] = found if len(found) > 1 or key.endswith("[]") else found[0]
    return {key.removesuffix("[]"): value for key, value in values.items() if key != "csrf_token"}


def safe_return_address(address: str | None) -> str:
    """Only go back to a page of this system (never to another website after signing in)."""
    if address and address.startswith("/") and not address.startswith("//") and "\\" not in address:
        return address
    return "/"

