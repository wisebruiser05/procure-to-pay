"""The people, and the masked, append-only audit log (Level 3: no passwords; two roles)."""

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from procure_to_pay.audit.personal_data_masking import mask, mask_text
from procure_to_pay.database.connection import database_session, get_engine
from procure_to_pay.database.tables import AuditEvent, Channel
from procure_to_pay.services import change_requests, people
from procure_to_pay.services.errors import NotAllowed
from tests.procure_to_pay.conftest import MANAGER, PROCUREMENT, acting


# --------------------------------------------------------------------------- the people

def test_the_acting_as_list_has_one_person_per_duty(session):
    assert sorted((person["employee_code"], person["role"]) for person in people.everyone(session)) == \
        [("EMP-101", "Procurement"), ("EMP-102", "Analyst"), ("EMP-103", "Analyst"), ("EMP-104", "Manager"),
         ("EMP-105", "Procurement"), ("EMP-106", "Analyst")]


@pytest.mark.parametrize("code", [None, "", "EMP-999", "EMP-107"])
def test_acting_as_nobody_or_an_unknown_person_is_refused(session, code):
    with pytest.raises(NotAllowed):
        people.actor_for(session, code)


def test_acting_as_gives_exactly_that_persons_role(session):
    actor = people.actor_for(session, " emp-104 ", Channel.MCP, "claude-code", "run-1")
    assert (actor.full_name, actor.role, actor.channel, actor.agent_name, actor.run_id) == \
        ("Ravi Shah", "Manager", "mcp", "claude-code", "run-1")


# --------------------------------------------------------------------------- masking personal data

def test_masking_hides_names_phones_emails_accounts_and_gstins():
    masked = mask_text("Call Kavya Menon on +91 98450 11223 or kavya.menon@brightline.example; "
                       "pay 50100234567812; GSTIN 29AABCB4721K1ZN; total 1234567890.50")
    assert "Kavya" not in masked and "K*** M***" in masked
    assert "98450" not in masked and "****1223" in masked
    assert "brightline.example" not in masked and "50100234567812" not in masked and "****7812" in masked
    assert "29AABCB4721K1ZN" not in masked and "1234567890.50" in masked  # amounts stay readable


def test_masking_by_field_name_and_secrets_never_logged():
    masked = mask({"contact_phone": "99001", "bank_account_number": "91802003456781", "password": "Secret-123",
                   "verification": {"called_by": "Asha Rao", "phone_number": "+91 99001 44556"},
                   "amount": "650.00"})
    assert masked["password"] == "[hidden]" and masked["bank_account_number"] == "****6781"
    assert masked["verification"] == {"called_by": "A*** R***", "phone_number": "****4556"}
    assert masked["amount"] == "650.00"


# --------------------------------------------------------------------------- the audit log

def test_requests_and_refusals_are_audited_with_masked_details(session):
    ravi = acting(session, MANAGER, Channel.MCP, "claude-code")
    with pytest.raises(NotAllowed):
        change_requests.submit_request(session, ravi, "record_invoice", {})
    with database_session() as reader:  # the refusal was written in its own transaction
        refusal = reader.scalars(select(AuditEvent).where(AuditEvent.outcome == "refused")
                                 .order_by(AuditEvent.id.desc())).first()
        assert (refusal.actor_employee_code, refusal.actor_role, refusal.channel, refusal.agent_name) == \
            ("EMP-104", "Manager", "mcp", "claude-code")
        assert "Ravi" not in str(refusal.details)


def test_new_supplier_details_are_masked_in_the_audit_log(session):
    neha = acting(session, PROCUREMENT)
    change_requests.submit_request(session, neha, "create_supplier", {"supplier": {
        "name": "Deccan Fasteners Pvt Ltd", "gstin": "27AAECD1234F1Z5", "pan": "AAECD1234F",
        "address": "Plot 4, MIDC Bhosari, Pune", "contact_name": "Sunita Pawar", "contact_phone": "+91 98220 33441",
        "contact_email": "sunita.pawar@deccan.example", "bank_name": "SBI", "bank_account_number": "38012345678",
        "bank_ifsc": "SBIN0001234", "payment_terms_days": 30}}, reason="New fastener source")
    session.flush()
    event = session.scalars(select(AuditEvent).where(AuditEvent.event_type == "change_requested")
                            .order_by(AuditEvent.id.desc())).first()
    for personal in ("38012345678", "98220", "sunita.pawar@", "27AAECD1234F1Z5"):
        assert personal not in str(event.details), personal


@pytest.mark.parametrize("statement", ["UPDATE audit_events SET outcome = 'success'", "DELETE FROM audit_events",
                                       "TRUNCATE audit_events"])
def test_audit_log_cannot_be_changed_deleted_or_emptied(session, statement):
    with get_engine().connect() as connection:
        connection.execute(text("INSERT INTO audit_events (event_type, action, outcome, channel, target_reference, "
                                "details) VALUES ('test', 'test', 'success', 'page', '', '{}')"))
        with pytest.raises(DBAPIError, match="append-only"):
            connection.execute(text(statement))
        connection.rollback()


def test_demo_history_is_in_the_audit_log_once(session):
    from procure_to_pay.audit.audit_log import search_events
    from procure_to_pay.seed_data.load_seed_data import record_demo_history

    ravi = acting(session, MANAGER)
    decisions = search_events(session, ravi, event_type="request_decided,invoice_approved", limit=50)
    assert decisions["total"] >= 10
    record_demo_history(session)  # a second run adds nothing
    session.flush()
    assert search_events(session, ravi, event_type="request_decided,invoice_approved")["total"] == decisions["total"]
