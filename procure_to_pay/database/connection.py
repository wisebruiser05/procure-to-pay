"""connection.py - how the system talks to its Postgres database.

One "engine" (a pool of open connections) is created per process. Every piece of work gets a
short-lived "session": it reads and writes, then either commits everything or nothing.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from procure_to_pay.settings import get_settings


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    # pool_pre_ping checks a connection is still alive before using it (the database may restart).
    return create_engine(get_settings().database_url, pool_pre_ping=True)


@lru_cache(maxsize=1)
def get_session_factory() -> sessionmaker[Session]:
    # expire_on_commit=False keeps loaded rows readable after commit, e.g. to show them on a page.
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


@contextmanager
def database_session() -> Iterator[Session]:
    """Use as `with database_session() as session:`. Commits at the end, rolls back on any error."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
