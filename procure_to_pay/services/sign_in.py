"""sign_in.py - checking a person's username and password for the agent page's login.

Every person signs in with their username (e.g. asha.rao) and the one demo password from .env
(PROCURE_TO_PAY_DEMO_PASSWORD). Only a hash of it is stored: scrypt with a different random salt per
person, so the stored text never reveals the password. A wrong username and a wrong password get the
same answer, and five wrong tries within a minute pause that username for a minute.
"""

import hashlib
import hmac
import secrets
import time
from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import User
from procure_to_pay.services.errors import NotAllowed
from procure_to_pay.settings import get_settings

WRONG_SIGN_IN = "Wrong username or password."
TOO_MANY_TRIES = "Too many tries; wait a minute."
MOST_WRONG_TRIES, PAUSE_SECONDS = 5, 60
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}


class WrongSignIn(NotAllowed):
    """Wrong username or password (answered with 401)."""


class TooManyTries(NotAllowed):
    """Five wrong tries in a minute for this username (answered with 429)."""


def demo_password() -> str:
    return get_settings().demo_password.strip()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def password_matches(password: str, stored: str | None) -> bool:
    try:
        kind, salt, expected = (stored or "").split("$")
    except ValueError:
        return False
    if kind != "scrypt" or not password:
        return False
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **SCRYPT)
    return hmac.compare_digest(digest.hex(), expected)


def set_demo_passwords(session: Session, only_missing: bool = False) -> int:
    """Give everyone the demo password (a fresh salt each). No demo password set: nobody can sign in."""
    password, changed = demo_password(), 0
    for user in session.scalars(select(User)):
        if only_missing and user.password_hash:
            continue
        user.password_hash = hash_password(password) if password else None
        changed += 1
    session.flush()
    return changed


_wrong_tries: dict[str, list[float]] = defaultdict(list)


def forget_tries() -> None:
    _wrong_tries.clear()


def check_sign_in(session: Session, username: str, password: str) -> User:
    """The person, or WrongSignIn / TooManyTries. Every wrong try counts against that username."""
    name = (username or "").strip().lower()[:60]
    now = time.monotonic()
    recent = [moment for moment in _wrong_tries[name] if now - moment < PAUSE_SECONDS]
    _wrong_tries[name] = recent
    if len(recent) >= MOST_WRONG_TRIES:
        raise TooManyTries(TOO_MANY_TRIES)
    user = session.scalar(select(User).where(func.lower(User.username) == name)) if name else None
    # Work out a hash even for an unknown name, so the answer time does not tell which names exist.
    if user is None:
        password_matches(password or "x", hash_password("not-a-real-password"))
    if user is None or not password_matches(password or "", user.password_hash):
        recent.append(now)
        raise WrongSignIn(WRONG_SIGN_IN)
    _wrong_tries.pop(name, None)
    return user
