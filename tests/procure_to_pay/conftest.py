"""Shared test setup for the system: every test run uses the separate `procure_to_pay_test` database, never demo data.

Before any procure_to_pay code is imported, PROCURE_TO_PAY_DATABASE_URL is pointed at the test database. The database is
then wiped and rebuilt with the real migrations, so the tests also prove the migrations work.
"""

import os
from pathlib import Path
from urllib.parse import quote

import pytest
from dotenv import dotenv_values


def local_test_database_url() -> str:
    """The test database in the Docker container on port 5433, with the same login Docker Compose gives it:
    from the environment, else from .env, else the default."""
    saved = dotenv_values(Path(__file__).resolve().parents[2] / ".env")
    def login(name: str) -> str:
        return os.environ.get(name) or saved.get(name) or "procure_to_pay"
    user, password = login("PROCURE_TO_PAY_DATABASE_USER"), login("PROCURE_TO_PAY_DATABASE_PASSWORD")
    return f"postgresql+psycopg://{quote(user, safe='')}:{quote(password, safe='')}@localhost:5433/procure_to_pay_test"


TEST_DATABASE_URL = os.environ.get("PROCURE_TO_PAY_TEST_DATABASE_URL") or local_test_database_url()
os.environ["PROCURE_TO_PAY_DATABASE_URL"] = TEST_DATABASE_URL
if not os.environ.get("PROCURE_TO_PAY_DEMO_TODAY"):  # unset, or empty as Docker Compose may pass it
    os.environ["PROCURE_TO_PAY_DEMO_TODAY"] = "2026-12-19"
# Two throw-away program keys, only for the test database (the real ones live in .env).
TEST_MCP_KEY = "test-mcp-key-0123456789abcdef"
TEST_PAGE_KEY = "test-page-key-0123456789abcdef"
os.environ["PROCURE_TO_PAY_MCP_KEY"] = TEST_MCP_KEY
os.environ["PROCURE_TO_PAY_PAGE_KEY"] = TEST_PAGE_KEY
# The demo password everyone signs in with, only for the test database.
TEST_DEMO_PASSWORD = "test-demo-password-2026"
os.environ["PROCURE_TO_PAY_DEMO_PASSWORD"] = TEST_DEMO_PASSWORD
PROCUREMENT, ANALYST, SECOND_ANALYST, MANAGER = "EMP-101", "EMP-102", "EMP-103", "EMP-104"

from sqlalchemy import text  # noqa: E402

from procure_to_pay.database.connection import get_engine, get_session_factory  # noqa: E402
from procure_to_pay.database.tables import Channel  # noqa: E402
from procure_to_pay.services.access_control import Actor  # noqa: E402
from procure_to_pay.settings import get_settings  # noqa: E402
from procure_to_pay.startup import upgrade_database_to_latest_version  # noqa: E402


def rebuild_test_database() -> None:
    """Drop everything in the test database and build it again from the migrations."""
    for cached in (get_settings, get_engine, get_session_factory):
        cached.cache_clear()
    with get_engine().begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    upgrade_database_to_latest_version()


@pytest.fixture(scope="session", autouse=True)
def test_database():
    rebuild_test_database()
    yield TEST_DATABASE_URL
    get_engine().dispose()


@pytest.fixture(scope="module")
def company_loaded():
    """A test database filled with the demo company, once per test file."""
    from procure_to_pay.seed_data.load_seed_data import load_everything

    rebuild_test_database()
    load_everything()
    yield
    rebuild_test_database()


@pytest.fixture
def session(company_loaded):
    """One piece of work per test, undone at the end, so every test starts from the same company data.
    (Refusals are written to the audit log in their own transaction and stay: the log is append-only.)"""
    work = get_session_factory()()
    yield work
    work.rollback()
    work.close()


def acting(session, employee_code: str, channel: str = Channel.PAGE, agent_name: str | None = None) -> Actor:
    """Who is acting: a demo person, on the agent page or through the MCP server / an agent."""
    from procure_to_pay.services.people import actor_for

    return actor_for(session, employee_code, channel, agent_name, "test-run" if agent_name else None)


def headers(key: str, employee_code: str, **extra: str) -> dict:
    """The headers a program sends: its key, and the person it acts for."""
    return {"Authorization": f"Bearer {key}", "X-Acting-As": employee_code, **extra}


def mcp_headers(employee_code: str, **extra: str) -> dict:
    return headers(TEST_MCP_KEY, employee_code, **extra)


def page_headers(employee_code: str, **extra: str) -> dict:
    return headers(TEST_PAGE_KEY, employee_code, **extra)
