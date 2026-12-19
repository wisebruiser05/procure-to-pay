"""users_and_api_keys.py - signing in, people's accounts, and the API keys programs use.

People sign in on the screens with a username and password. Programs (MCP clients and AI agents) use
a personal API key instead: a long secret tied to one person, so the program gets exactly that
person's role. Neither passwords nor keys are ever stored: only a one-way "hash" of each, which can
check a presented secret but can never be turned back into it.

Only the Admin manages accounts and keys. A new password or key is shown once, when it is made.
"""

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from procure_to_pay.audit import audit_log
from procure_to_pay.database.tables import ApiKey, ApiKeyKind, Channel, Role, User
from procure_to_pay.services.access_control import Actor, Permission, require, require_person_on_screen
from procure_to_pay.services.errors import BusinessRuleError, NotAllowed, NotFound

MINIMUM_PASSWORD_LENGTH = 10
API_KEY_START = "p2p_"  # every key starts like this, so a leaked key is easy to recognise in a scan
AGENT_KEY_MINUTES = 60  # an agent app sign-in lasts this long
WRONG_SIGN_IN = "That username and password do not match an active account."


class AgentChannelRefused(NotAllowed):
    """A valid personal key asked to act as the agent app (answered with 403, not 401: the key itself is fine)."""

# scrypt: a deliberately slow password hash, so guessing passwords by brute force is expensive.
SCRYPT_COST, SCRYPT_BLOCK_SIZE, SCRYPT_PARALLELISM = 2**14, 8, 1


def now() -> datetime:
    return datetime.now(timezone.utc)


# ----------------------------------------------------------------------------------- passwords

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)  # a random salt: two people with the same password get different hashes
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_COST, r=SCRYPT_BLOCK_SIZE, p=SCRYPT_PARALLELISM)
    return f"scrypt${SCRYPT_COST}${SCRYPT_BLOCK_SIZE}${SCRYPT_PARALLELISM}${salt.hex()}${digest.hex()}"


def password_matches(password: str, stored_hash: str | None) -> bool:
    if not stored_hash:
        return False
    try:
        _, cost, block_size, parallelism, salt, expected = stored_hash.split("$")
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(cost), r=int(block_size),
                                p=int(parallelism))
    except ValueError:
        return False
    return hmac.compare_digest(digest.hex(), expected)  # compares in constant time: no timing hints


def password_problems(password: str) -> list[str]:
    problems = []
    if len(password) < MINIMUM_PASSWORD_LENGTH:
        problems.append(f"at least {MINIMUM_PASSWORD_LENGTH} characters")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        problems.append("both letters and digits")
    return problems


def make_temporary_password() -> str:
    return f"Tmp-{secrets.token_urlsafe(9)}7"


# ----------------------------------------------------------------------------------- signing in

def sign_in(session: Session, username: str, password: str, channel: str = Channel.SCREEN) -> User:
    """Check a username and password. The same message is given whether the username or the password
    was wrong, so no door (the screens or the agent app) ever reveals which usernames exist."""
    user = session.scalar(select(User).where(func.lower(User.username) == (username or "").strip().lower()))
    if user is None or not user.is_active or not password_matches(password or "", user.password_hash):
        audit_log.record_separately(None, "sign_in", "sign in", outcome="refused", channel=channel,
                                    details={"username": (username or "")[:60]})
        raise NotAllowed(WRONG_SIGN_IN)
    user.last_signed_in_at = now()
    audit_log.record(session, Actor.from_user(user, channel=channel), "sign_in", "sign in")
    return user


def issue_agent_key(session: Session, username: str, password: str) -> tuple[ApiKey, str]:
    """A person signs in to the agent app. Their password is checked here, and the agent app gets a key
    that acts for them, through the 'agent' channel only, for AGENT_KEY_MINUTES or until sign-out.
    Only people who do business work get one: the Admin sees no business records."""
    user = sign_in(session, username, password, channel=Channel.AGENT)
    person = Actor.from_user(user, channel=Channel.AGENT)
    require(person, Permission.VIEW_RECORDS)
    full_key = API_KEY_START + secrets.token_urlsafe(32)
    issued_at = now()
    api_key = ApiKey(user_id=user.id, label="Agent app sign-in", key_prefix=full_key[:12],
                     key_hash=hash_api_key(full_key), kind=ApiKeyKind.AGENT,
                     created_at=issued_at, expires_at=issued_at + timedelta(minutes=AGENT_KEY_MINUTES))
    session.add(api_key)
    session.flush()
    audit_log.record(session, person, "account", "agent app sign-in key issued", target_reference=user.employee_code,
                     details={"key_prefix": api_key.key_prefix, "expires_at": api_key.expires_at})
    return api_key, full_key


def change_own_password(session: Session, actor: Actor, current_password: str, new_password: str) -> None:
    user = session.get(User, actor.user_id)
    if not password_matches(current_password, user.password_hash):
        raise NotAllowed("Your current password is not correct.")
    if problems := password_problems(new_password):
        raise BusinessRuleError(f"The new password needs {' and '.join(problems)}.")
    user.password_hash = hash_password(new_password)
    audit_log.record(session, actor, "account", "change own password", target_reference=user.employee_code)


# ----------------------------------------------------------------------------------- accounts (Admin)

def list_users(session: Session, actor: Actor) -> list[User]:
    require(actor, Permission.MANAGE_USERS_AND_KEYS)
    return list(session.scalars(select(User).order_by(User.employee_code)))


def next_employee_code(session: Session) -> str:
    numbers = [int(code.split("-")[1]) for code in session.scalars(select(User.employee_code)) if code[4:].isdigit()]
    return f"EMP-{max(numbers, default=100) + 1}"


def create_user(session: Session, actor: Actor, *, full_name: str, username: str, role: str, job_title: str = "",
                email: str = "") -> tuple[User, str]:
    """A new account with a temporary password, returned once for the Admin to pass on."""
    require(actor, Permission.MANAGE_USERS_AND_KEYS)
    require_person_on_screen(actor, "Creating an account")
    username = (username or "").strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9._-]{2,59}", username):
        raise BusinessRuleError("A username is 3 to 60 lowercase letters, digits, dots or dashes, "
                                "starting with a letter (for example asha.rao).")
    if not (full_name or "").strip():
        raise BusinessRuleError("Please give the person's full name.")
    if role not in set(Role):
        raise BusinessRuleError(f"The role must be one of: {', '.join(Role)}.")
    if session.scalar(select(User).where(User.username == username)):
        raise BusinessRuleError(f"The username {username} is already taken.")
    temporary_password = make_temporary_password()
    user = User(employee_code=next_employee_code(session), username=username, full_name=full_name.strip(),
                role=role, job_title=job_title.strip(), email=email.strip(), is_active=True,
                password_hash=hash_password(temporary_password))
    session.add(user)
    session.flush()
    audit_log.record(session, actor, "account", "create user", target_reference=user.employee_code,
                     details={"role": role, "username": username})
    return user, temporary_password


def existing_user(session: Session, user_id) -> User:
    user = session.get(User, user_id)
    if user is None:
        raise NotFound(f"There is no user #{user_id}.")
    return user


def set_user_active(session: Session, actor: Actor, user_id: int, active: bool) -> User:
    require(actor, Permission.MANAGE_USERS_AND_KEYS)
    require_person_on_screen(actor, "Changing an account")
    user = existing_user(session, user_id)
    if user.id == actor.user_id and not active:
        raise BusinessRuleError("You cannot deactivate your own account.")
    user.is_active = active
    audit_log.record(session, actor, "account", "activate user" if active else "deactivate user",
                     target_reference=user.employee_code)
    return user


def reset_password(session: Session, actor: Actor, user_id: int) -> str:
    require(actor, Permission.MANAGE_USERS_AND_KEYS)
    require_person_on_screen(actor, "Resetting a password")
    user = existing_user(session, user_id)
    temporary_password = make_temporary_password()
    user.password_hash = hash_password(temporary_password)
    audit_log.record(session, actor, "account", "reset password", target_reference=user.employee_code)
    return temporary_password


# ----------------------------------------------------------------------------------- API keys

def hash_api_key(full_key: str) -> str:
    return hashlib.sha256(full_key.encode()).hexdigest()


def list_api_keys(session: Session, actor: Actor) -> list[ApiKey]:
    require(actor, Permission.MANAGE_USERS_AND_KEYS)
    return list(session.scalars(select(ApiKey).where(ApiKey.kind == ApiKeyKind.PERSONAL)
                                .order_by(ApiKey.created_at.desc())))


def create_api_key(session: Session, actor: Actor, user_id: int, label: str) -> tuple[ApiKey, str]:
    """A new key for one person. The full key is returned once; only its hash is kept."""
    require(actor, Permission.MANAGE_USERS_AND_KEYS)
    require_person_on_screen(actor, "Creating an API key")
    owner = session.get(User, user_id)
    if owner is None or not owner.is_active:
        raise BusinessRuleError("API keys can only be made for an active account.")
    if not (label or "").strip():
        raise BusinessRuleError("Give the key a label that says where it is used, e.g. 'Asha - Claude Code'.")
    full_key = API_KEY_START + secrets.token_urlsafe(32)
    api_key = ApiKey(user_id=owner.id, label=label.strip()[:120], key_prefix=full_key[:12],
                     key_hash=hash_api_key(full_key), created_by_user_id=actor.user_id)
    session.add(api_key)
    session.flush()
    audit_log.record(session, actor, "account", "create API key", target_reference=owner.employee_code,
                     details={"label": api_key.label, "key_prefix": api_key.key_prefix})
    return api_key, full_key


def revoke_api_key(session: Session, actor: Actor, api_key_id: int) -> ApiKey:
    require(actor, Permission.MANAGE_USERS_AND_KEYS)
    require_person_on_screen(actor, "Revoking an API key")
    api_key = session.get(ApiKey, api_key_id)
    if api_key is None:
        raise NotFound(f"There is no API key #{api_key_id}.")
    if api_key.revoked_at is None:
        api_key.revoked_at = now()
        audit_log.record(session, actor, "account", "revoke API key", target_reference=api_key.user.employee_code,
                         details={"key_prefix": api_key.key_prefix})
    return api_key


def end_agent_key(session: Session, actor: Actor, presented_key: str) -> None:
    """Sign-out from the agent app: the key that made this call stops working at once."""
    api_key = session.scalar(select(ApiKey).where(ApiKey.key_hash == hash_api_key((presented_key or "").strip())))
    if api_key is None or api_key.kind != ApiKeyKind.AGENT:
        raise BusinessRuleError("Only an agent app sign-in can be ended here. Personal keys are revoked by the Admin.")
    if api_key.revoked_at is None:
        api_key.revoked_at = now()
        audit_log.record(session, actor, "sign_in", "sign out of the agent app", target_reference=actor.employee_code)


def actor_for_api_key(session: Session, presented_key: str | None, channel: str = Channel.API,
                      agent_name: str | None = None, run_id: str | None = None) -> Actor:
    """Who a program is acting for. Refused if the key is missing, unknown, revoked, or its person is
    deactivated. A key never makes the program a 'person on screen', so it can never approve anything."""
    if channel == Channel.SCREEN:
        channel = Channel.API
    key = (presented_key or "").strip()
    if key.lower().startswith("bearer "):
        key = key[7:].strip()
    api_key = session.scalar(select(ApiKey).where(ApiKey.key_hash == hash_api_key(key))) if key else None
    expired = api_key is not None and api_key.expires_at is not None and api_key.expires_at <= now()
    if api_key is None or api_key.revoked_at is not None or not api_key.user.is_active or expired:
        audit_log.record_separately(None, "authentication", "API key check", outcome="refused", channel=channel,
                                    details={"key_start": key[:8] if key else "(none)", "agent_name": agent_name,
                                             "reason": "expired" if expired else None})
        if expired:
            raise NotAllowed(f"This agent app sign-in has ended after {AGENT_KEY_MINUTES} minutes. "
                             "Please sign in again.")
        raise NotAllowed("A valid API key is needed. Ask the Admin for a personal key and send it as "
                         "'Authorization: Bearer <key>'.")
    if api_key.kind == ApiKeyKind.AGENT:
        channel = Channel.AGENT  # whichever door it comes through (MCP or the API), it is the agent app working
    elif channel == Channel.AGENT:
        raise AgentChannelRefused("The 'agent' channel is only for the agent app's sign-in keys. "
                                  "Personal keys use 'api' or 'mcp'.")
    api_key.last_used_at = now()
    return Actor.from_user(api_key.user, channel=channel, agent_name=(agent_name or None) and agent_name[:60],
                           run_id=(run_id or None) and run_id[:64])
