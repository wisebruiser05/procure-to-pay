"""Agent tests that need the real application (run in-process) share part A's throw-away test database.
Importing part A's test setup points the application at that database before anything else loads."""

from tests.procure_to_pay.conftest import acting, company_loaded, session, test_database

__all__ = ["acting", "company_loaded", "session", "test_database"]  # shared fixtures, used by name
