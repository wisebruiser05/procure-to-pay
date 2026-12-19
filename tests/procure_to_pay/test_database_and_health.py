"""The foundation: the database is built by the migrations, the audit log cannot be rewritten,
and the system answers its health check."""

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError

from procure_to_pay.database.connection import database_session, get_engine
from procure_to_pay.database.tables import AuditEvent, Base
from procure_to_pay.main import create_application


def test_migrations_create_every_table_defined_in_the_code():
    tables_in_database = set(inspect(get_engine()).get_table_names())
    tables_in_code = set(Base.metadata.tables)
    assert tables_in_code <= tables_in_database
    assert "alembic_version" in tables_in_database


def test_vector_extension_is_installed_for_document_search():
    with database_session() as session:
        installed = session.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")).scalar()
    assert installed == 1


def test_audit_log_accepts_new_rows_but_refuses_changes_and_deletions():
    with database_session() as session:
        event = AuditEvent(event_type="test", action="write a row", channel="screen", details={})
        session.add(event)
        session.flush()
        event_id = event.id

    with pytest.raises(DBAPIError, match="append-only"):
        with database_session() as session:
            session.execute(text("UPDATE audit_events SET action = 'rewritten' WHERE id = :id"), {"id": event_id})

    with pytest.raises(DBAPIError, match="append-only"):
        with database_session() as session:
            session.execute(text("DELETE FROM audit_events WHERE id = :id"), {"id": event_id})

    with database_session() as session:
        assert session.get(AuditEvent, event_id).action == "write a row"


def test_health_check_reports_healthy_when_the_database_answers():
    response = TestClient(create_application()).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "database": "reachable"}


def test_only_the_slim_tables_and_columns_exist():
    """Only the tables this system needs: no API keys, two-Manager approvals or due dates; a person has a
    username and a password hash only; each person's chats have their own two tables."""
    database = inspect(get_engine())
    tables = set(database.get_table_names())
    assert {"users", "suppliers", "items", "purchase_orders", "purchase_order_lines", "goods_receipts",
            "goods_receipt_lines", "invoices", "invoice_lines", "change_requests", "audit_events",
            "company_documents", "document_chunks", "chats", "chat_messages"} <= tables
    assert not {"api_keys", "invoice_approvals"} & tables
    user_columns = {column["name"] for column in database.get_columns("users")}
    assert {"username", "password_hash"} <= user_columns and not {"password", "last_signed_in_at"} & user_columns
    assert "due_date" not in {column["name"] for column in database.get_columns("invoices")}
    assert not {"bank_details_verified_at", "bank_details_changed_at"} & \
        {column["name"] for column in database.get_columns("suppliers")}
    with database_session() as session:
        assert session.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0003"


def test_the_database_viewer_starts_with_the_database_and_answers_only_on_this_computer():
    services = yaml.safe_load((Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text())["services"]
    viewer = services["database-viewer"]
    assert viewer["image"] == "adminer:6.3.2"  # a fixed version, not whatever "latest" is today
    assert viewer["ports"] == ["127.0.0.1:8080:8080"]  # never reachable from other computers
    assert viewer["environment"]["ADMINER_DEFAULT_SERVER"] == "database"
    assert viewer["depends_on"]["database"]["condition"] == "service_healthy"
    assert "healthcheck" in viewer
