"""sign_in_pause.py - five wrong passwords for one username within ten minutes pause signing in for that
username for ten minutes. The screens and the agent app share the count, so guessing a password through
either door is slowed down in the same way."""

import time
from collections import defaultdict, deque

from procure_to_pay.services.errors import NotAllowed

ATTEMPTS_ALLOWED, PAUSE_SECONDS = 5, 600
recent_failures: dict[str, deque] = defaultdict(deque)


class PausedSignIn(NotAllowed):
    """Too many wrong passwords for this username (the REST API answers 429)."""


def paused_for(username: str) -> int:
    """Seconds until this username may try again (0 = may try now)."""
    failures = recent_failures[username]
    while failures and time.time() - failures[0] > PAUSE_SECONDS:
        failures.popleft()
    return int(PAUSE_SECONDS - (time.time() - failures[0])) if len(failures) >= ATTEMPTS_ALLOWED else 0


def note_failure(username: str) -> None:
    recent_failures[username].append(time.time())


def forget_failures(username: str) -> None:
    recent_failures.pop(username, None)


def wait_message(seconds: int) -> str:
    return f"Too many wrong attempts. Please wait {seconds // 60 + 1} minutes and try again."
