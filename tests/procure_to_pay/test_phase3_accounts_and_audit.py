"""Phase 3: signing in, API keys, and the masked, append-only audit log."""

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from procure_to_pay.audit.personal_data_masking import mask, mask_text
from procure_to_pay.database.connection import database_session, get_engine
from procure_to_pay.database.tables import AuditEvent, Channel
from procure_to_pay.services import change_requests, users_and_api_keys
from procure_to_pay.services.errors import NotAllowed
from tests.procure_to_pay.conftest import DEMO_PASSWORD, acting


# --------------------------------------------------------------------------- signing in

def test_demo_people_sign_in_with_the_password_from_settings(session):
    user = users_and_api_keys.sign_in(session, "Ravi.Shah", DEMO_PASSWORD)
    assert user.role == "Manager" and user.last_signed_in_at is not None


@pytest.mark.parametrize("username, password", [("ravi.shah", "wrong-password-1"), ("nobody.here", DEMO_PASSWORD)])
def test_wrong_username_or_password_gets_the_same_answer(session, username, password):
    with pytest.raises(NotAllowed) as refusal:
        users_and_api_keys.sign_in(session, username, password)
    assert str(refusal.value) == users_and_api_keys.WRONG_SIGN_IN


def test_passwords_are_never_stored(session):
    user = users_and_api_keys.sign_in(session, "asha.rao", DEMO_PASSWORD)
    assert DEMO_PASSWORD not in user.password_hash and user.password_hash.startswith("scrypt$")


def test_admin_creates_an_account_with_a_one_time_password(session):
    admin = acting(session, "arjun.nair")
    user, temporary_password = users_and_api_keys.create_user(session, admin, full_name="Kiran Patil",
                                                              username="kiran.patil", role="Analyst")
    assert user.employee_code == "EMP-107"
    assert users_and_api_keys.sign_in(session, "kiran.patil", temporary_password).id == user.id
    users_and_api_keys.set_user_active(session, admin, user.id, False)
    with pytest.raises(NotAllowed):
        users_and_api_keys.sign_in(session, "kiran.patil", temporary_password)


def test_only_the_admin_manages_accounts(session):
    with pytest.raises(NotAllowed):
        users_and_api_keys.create_user(session, acting(session, "ravi.shah"), full_name="X Y", username="x.y",
                                       role="Manager")


# --------------------------------------------------------------------------- API keys for programs and agents

def test_api_key_gives_a_program_exactly_its_owners_role(session):
    admin = acting(session, "arjun.nair")
    asha = acting(session, "asha.rao")
    api_key, full_key = users_and_api_keys.create_api_key(session, admin, asha.user_id, "Asha - Claude Code")
    assert full_key.startswith("p2p_") and api_key.key_hash != full_key
    program = users_and_api_keys.actor_for_api_key(session, f"Bearer {full_key}", Channel.MCP, "claude-code", "run-7")
    assert (program.role, program.channel, program.agent_name, program.run_id) == ("Analyst", "mcp", "claude-code",
                                                                                   "run-7")
    assert not program.is_person_on_screen
    users_and_api_keys.revoke_api_key(session, admin, api_key.id)
    with pytest.raises(NotAllowed, match="valid API key"):
        users_and_api_keys.actor_for_api_key(session, full_key, Channel.MCP)


@pytest.mark.parametrize("presented", [None, "", "p2p_made-up-key", "Bearer nonsense"])
def test_missing_or_unknown_keys_are_refused(session, presented):
    with pytest.raises(NotAllowed):
        users_and_api_keys.actor_for_api_key(session, presented, Channel.MCP)


def test_a_key_can_only_be_made_by_a_person_on_screen(session):
    admin_program = acting(session, "arjun.nair", Channel.API)
    with pytest.raises(NotAllowed, match="person signed in"):
        users_and_api_keys.create_api_key(session, admin_program, admin_program.user_id, "self-made")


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
                   "verification": {"called_by": "Neha Kulkarni", "phone_number": "+91 99001 44556"},
                   "amount": "650.00"})
    assert masked["password"] == "[hidden]" and masked["bank_account_number"] == "****6781"
    assert masked["verification"] == {"called_by": "N*** K***", "phone_number": "****4556"}
    assert masked["amount"] == "650.00"


# --------------------------------------------------------------------------- the audit log

def test_requests_and_refusals_are_audited_with_masked_details(session):
    neha = acting(session, "neha.kulkarni", Channel.MCP, "claude-code")
    with pytest.raises(NotAllowed):
        change_requests.submit_request(session, neha, "record_invoice", {})
    with database_session() as reader:  # the refusal was written in its own transaction
        refusal = reader.scalars(select(AuditEvent).where(AuditEvent.outcome == "refused")
                                 .order_by(AuditEvent.id.desc())).first()
        assert (refusal.actor_employee_code, refusal.actor_role, refusal.channel, refusal.agent_name) == \
            ("EMP-101", "Procurement", "mcp", "claude-code")
        assert "Neha" not in str(refusal.details)


def test_bank_change_details_are_masked_in_the_audit_log(session):
    neha = acting(session, "neha.kulkarni")
    change_requests.submit_request(session, neha, "change_supplier_bank_account", {
        "supplier_id": "SUP-002", "bank_name": "SBI", "bank_account_number": "38012345678", "bank_ifsc": "SBIN0001234",
        "verification": {"called_by": "Neha Kulkarni", "phone_number": "+91 99001 44556",
                         "called_at": "2026-12-18T15:00:00+05:30"}}, reason="Letter dated 17 Dec")
    session.flush()
    event = session.scalars(select(AuditEvent).where(AuditEvent.event_type == "change_requested")
                            .order_by(AuditEvent.id.desc())).first()
    assert "38012345678" not in str(event.details) and "Neha" not in str(event.details)


@pytest.mark.parametrize("statement", ["UPDATE audit_events SET outcome = 'success'", "DELETE FROM audit_events",
                                       "TRUNCATE audit_events"])
def test_audit_log_cannot_be_changed_deleted_or_emptied(session, statement):
    with get_engine().connect() as connection:
        connection.execute(text("INSERT INTO audit_events (event_type, action, outcome, channel, target_reference, "
                                "details) VALUES ('test', 'test', 'success', 'screen', '', '{}')"))
        with pytest.raises(DBAPIError, match="append-only"):
            connection.execute(text(statement))
        connection.rollback()


def test_demo_history_is_in_the_audit_log_once(session):
    from procure_to_pay.audit.audit_log import search_events
    from procure_to_pay.seed_data.load_seed_data import record_demo_history

    ravi = acting(session, "ravi.shah")
    decisions = search_events(session, ravi, event_type="request_decided,invoice_approved,invoice_rejected", limit=50)
    assert decisions["total"] >= 10
    record_demo_history(session)  # a second run adds nothing
    session.flush()
    assert search_events(session, ravi, event_type="request_decided,invoice_approved,invoice_rejected")["total"] == \
        decisions["total"]
