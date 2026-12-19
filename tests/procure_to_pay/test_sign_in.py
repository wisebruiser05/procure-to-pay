"""Signing in: every person has a username and the one demo password from .env, stored only as a hash.
Only the agent page (its key) may check a password; wrong answers all look the same, and five wrong
tries in a minute pause that username. Every try is in the audit log, with the username masked."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import AuditEvent, User
from procure_to_pay.main import create_application
from procure_to_pay.seed_data import company_data as data
from procure_to_pay.services import sign_in
from tests.procure_to_pay.conftest import TEST_DEMO_PASSWORD, TEST_MCP_KEY, TEST_PAGE_KEY

PAGE = {"Authorization": f"Bearer {TEST_PAGE_KEY}"}


@pytest.fixture(scope="module")
def client(company_loaded) -> TestClient:
    return TestClient(create_application())


@pytest.fixture(autouse=True)
def fresh_tries():
    sign_in.forget_tries()
    yield
    sign_in.forget_tries()


def test_every_person_has_a_username_and_no_plain_password_is_stored(company_loaded):
    with database_session() as session:
        people = list(session.scalars(select(User)))
    assert len(people) == len(data.USERS) == 6
    for person in people:
        assert person.username == person.full_name.lower().replace(" ", ".")
        assert person.password_hash.startswith("scrypt$")
        assert TEST_DEMO_PASSWORD not in person.password_hash


def test_the_right_password_signs_in_and_returns_the_person(client):
    answer = client.post("/api/v1/sign-in", headers=PAGE, json={"username": "Ravi.Shah ", "password": TEST_DEMO_PASSWORD})
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"employee_code": "EMP-104", "full_name": "Ravi Shah", "role": "Manager",
                             "job_title": "AP Manager"}


@pytest.mark.parametrize("username, password", [("ravi.shah", "not-the-password"), ("nobody.here", TEST_DEMO_PASSWORD),
                                                ("", "")])
def test_a_wrong_password_or_unknown_name_gets_the_same_answer(client, username, password):
    answer = client.post("/api/v1/sign-in", headers=PAGE, json={"username": username, "password": password})
    assert answer.status_code == 401
    assert answer.json() == {"error": "Wrong username or password.", "kind": "wrong_sign_in"}


def test_five_wrong_tries_pause_that_username(client):
    for _ in range(5):
        assert client.post("/api/v1/sign-in", headers=PAGE,
                           json={"username": "asha.rao", "password": "guess"}).status_code == 401
    paused = client.post("/api/v1/sign-in", headers=PAGE, json={"username": "asha.rao", "password": TEST_DEMO_PASSWORD})
    assert paused.status_code == 429 and paused.json()["error"] == "Too many tries; wait a minute."
    other = client.post("/api/v1/sign-in", headers=PAGE, json={"username": "vikram.joshi", "password": TEST_DEMO_PASSWORD})
    assert other.status_code == 200  # only that username is paused


def test_only_the_page_key_may_sign_in(client):
    mcp = client.post("/api/v1/sign-in", headers={"Authorization": f"Bearer {TEST_MCP_KEY}"},
                      json={"username": "ravi.shah", "password": TEST_DEMO_PASSWORD})
    assert mcp.status_code == 403
    nothing = client.post("/api/v1/sign-in", json={"username": "ravi.shah", "password": TEST_DEMO_PASSWORD})
    assert nothing.status_code == 401


def test_sign_in_is_audited_with_the_username_masked(client):
    client.post("/api/v1/sign-in", headers=PAGE, json={"username": "neha.kulkarni", "password": "wrong"})
    client.post("/api/v1/sign-in", headers=PAGE, json={"username": "neha.kulkarni", "password": TEST_DEMO_PASSWORD})
    with database_session() as session:
        lines = list(session.scalars(select(AuditEvent).where(AuditEvent.event_type == "sign_in")
                                     .order_by(AuditEvent.id.desc()).limit(2)))
    assert [line.outcome for line in lines] == ["success", "refused"]
    assert lines[0].actor_employee_code == "EMP-101"
    for line in lines:
        assert "neha.kulkarni" not in str(line.details) and TEST_DEMO_PASSWORD not in str(line.details)


def test_no_demo_password_means_sign_in_is_not_set_up(client, monkeypatch):
    monkeypatch.setattr(sign_in, "demo_password", lambda: "")
    with database_session() as session:
        sign_in.set_demo_passwords(session)
    try:
        answer = client.post("/api/v1/sign-in", headers=PAGE, json={"username": "ravi.shah", "password": ""})
        assert answer.status_code == 401
        answer = client.post("/api/v1/sign-in", headers=PAGE, json={"username": "ravi.shah", "password": "anything"})
        assert answer.status_code == 401
    finally:
        monkeypatch.undo()
        with database_session() as session:
            sign_in.set_demo_passwords(session)


def test_reset_demo_passwords_sets_every_hash_again(company_loaded):
    with database_session() as session:
        before = {user.username: user.password_hash for user in session.scalars(select(User))}
        assert sign_in.set_demo_passwords(session) == 6
    with database_session() as session:
        after = {user.username: user.password_hash for user in session.scalars(select(User))}
    assert before.keys() == after.keys() and all(before[name] != after[name] for name in before)  # new salts
    assert all(sign_in.password_matches(TEST_DEMO_PASSWORD, stored) for stored in after.values())
