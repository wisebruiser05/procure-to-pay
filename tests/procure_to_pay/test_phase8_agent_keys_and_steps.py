"""Phase 8 (sub-project B, part B1): the application side of the agent app.

A person signs in to the agent app with their usual username and password. The application checks
them and issues an AGENT KEY: it acts for that person (their role, never more), only through the
'agent' channel, for 60 minutes or until sign-out. The agent records its own steps in the audit log.
"""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import ApiKeyKind, AuditEvent, Channel, ChangeRequest, Role
from procure_to_pay.documents.document_ingestion import ingest_all_documents
from procure_to_pay.main import create_application
from procure_to_pay.services import users_and_api_keys
from procure_to_pay.services.errors import NotAllowed
from tests.procure_to_pay.conftest import DEMO_PASSWORD, acting


@pytest.fixture(scope="module")
def application(company_loaded):
    ingest_all_documents()
    return create_application()


@pytest.fixture(scope="module")
def client(application) -> TestClient:
    return TestClient(application)


# --------------------------------------------------------------------------- B1.1 issuing agent keys

def test_signing_in_to_the_agent_app_gives_a_60_minute_agent_key(session):
    api_key, full_key = users_and_api_keys.issue_agent_key(session, "asha.rao", DEMO_PASSWORD)
    assert full_key.startswith("p2p_") and api_key.kind == ApiKeyKind.AGENT
    lifetime = api_key.expires_at - api_key.created_at
    assert timedelta(minutes=59) < lifetime <= timedelta(minutes=60)
    assert api_key.key_hash != full_key  # only the fingerprint is stored


def test_a_wrong_password_gets_no_agent_key(session):
    with pytest.raises(NotAllowed, match="do not match"):
        users_and_api_keys.issue_agent_key(session, "asha.rao", "not-the-password-1")


def test_admin_gets_no_agent_key(session):
    with pytest.raises(NotAllowed, match="may not view"):
        users_and_api_keys.issue_agent_key(session, "arjun.nair", DEMO_PASSWORD)


# --------------------------------------------------------------------------- B1.2 what an agent key may do

def test_the_agent_key_carries_the_persons_role_through_the_agent_channel(session):
    _, full_key = users_and_api_keys.issue_agent_key(session, "asha.rao", DEMO_PASSWORD)
    actor = users_and_api_keys.actor_for_api_key(session, full_key, channel=Channel.MCP, run_id="run-1")
    assert (actor.full_name, actor.role, actor.channel, actor.run_id) == ("Asha Rao", Role.ANALYST, Channel.AGENT, "run-1")
    assert not actor.is_person_on_screen  # so it can never approve anything


def test_an_agent_key_stops_working_after_60_minutes(session):
    api_key, full_key = users_and_api_keys.issue_agent_key(session, "asha.rao", DEMO_PASSWORD)
    api_key.expires_at = users_and_api_keys.now() - timedelta(seconds=1)
    with pytest.raises(NotAllowed, match="sign in again"):
        users_and_api_keys.actor_for_api_key(session, full_key)


def test_a_personal_key_cannot_pretend_to_be_the_agent_app(client, session):
    admin, owner = acting(session, "arjun.nair"), acting(session, "asha.rao")
    _, personal_key = users_and_api_keys.create_api_key(session, admin, owner.user_id, "Asha - scripts")
    session.commit()
    response = client.get("/api/v1/me", headers={"Authorization": f"Bearer {personal_key}", "X-Channel": "agent"})
    assert response.status_code == 403 and "agent app" in response.json()["error"]


def test_the_admin_key_list_shows_personal_keys_only(session):
    users_and_api_keys.issue_agent_key(session, "asha.rao", DEMO_PASSWORD)
    listed = users_and_api_keys.list_api_keys(session, acting(session, "arjun.nair"))
    assert listed and all(key.kind == ApiKeyKind.PERSONAL for key in listed)


# --------------------------------------------------------------------------- B1.3 the agent app's sign-in door

def agent_sign_in(client, username="asha.rao", password=DEMO_PASSWORD):
    return client.post("/api/v1/agent-keys", json={"username": username, "password": password})


def test_the_agent_app_signs_in_through_the_rest_api(client):
    answer = agent_sign_in(client)
    assert answer.status_code == 201
    body = answer.json()
    assert body["api_key"].startswith("p2p_") and body["expires_at"]
    assert (body["person"]["full_name"], body["person"]["role"]) == ("Asha Rao", Role.ANALYST)
    me = client.get("/api/v1/me", headers={"Authorization": f"Bearer {body['api_key']}"}).json()
    assert me["channel"] == Channel.AGENT


def test_agent_sign_in_refusals_are_clear(client):
    wrong = agent_sign_in(client, password="wrong-password-1")
    assert wrong.status_code == 401 and "do not match" in wrong.json()["error"]
    admin = agent_sign_in(client, username="arjun.nair")
    assert admin.status_code == 403 and "may not view" in admin.json()["error"]
    assert client.post("/api/v1/agent-keys", json={"username": "", "password": ""}).status_code == 422


def test_wrong_passwords_pause_the_agent_app_too(client):
    for _ in range(5):
        agent_sign_in(client, username="vikram.joshi", password="wrong-password-1")
    paused = agent_sign_in(client, username="vikram.joshi")  # even the right password waits now
    assert paused.status_code == 429 and "wait" in paused.json()["error"]


def test_signing_out_of_the_agent_app_stops_the_key_at_once(client):
    key = agent_sign_in(client, username="meera.pillai").json()["api_key"]
    headers = {"Authorization": f"Bearer {key}"}
    assert client.post("/api/v1/agent-keys/end", headers=headers).status_code == 200
    assert client.get("/api/v1/me", headers=headers).status_code == 401


# --------------------------------------------------------------------------- B1.4 the agent's own steps

def agent_headers(client, run_id="run-b1-1", username="asha.rao"):
    key = agent_sign_in(client, username=username).json()["api_key"]
    return {"Authorization": f"Bearer {key}", "X-Run-Id": run_id, "X-Agent-Name": "supervisor"}


def run_events(run_id):
    with database_session() as session:
        return [(event.event_type, event.channel, event.agent_name, event.action, event.details)
                for event in session.query(AuditEvent).filter(AuditEvent.run_id == run_id).order_by(AuditEvent.id)]


def test_agent_steps_are_written_to_the_audit_log(client):
    headers = agent_headers(client, run_id="run-b1-steps")
    step = {"agent": "intake", "step": "read 3 pages with the vision model",
            "details": {"duration_ms": 8100, "model": "qwen2.5-vl-7b", "tokens": 2210}}
    assert client.post("/api/v1/agent-steps", json=step, headers=headers).status_code == 201
    recorded = [event for event in run_events("run-b1-steps") if event[0] == "agent_step"]
    assert [event[1:4] for event in recorded] == [("agent", "intake", "read 3 pages with the vision model")]


def test_agent_step_details_are_masked(client):
    headers = agent_headers(client, run_id="run-b1-mask")
    step = {"agent": "intake", "step": "read the supplier block",
            "details": {"supplier_phone": "+91 98200 12345", "bank_account": "50100234567890"}}
    assert client.post("/api/v1/agent-steps", json=step, headers=headers).status_code == 201
    stored = str([event[4] for event in run_events("run-b1-mask") if event[0] == "agent_step"])
    assert stored != "[]" and "98200 12345" not in stored and "50100234567890" not in stored


def test_only_the_agent_app_records_agent_steps(client, session):
    admin, owner = acting(session, "arjun.nair"), acting(session, "asha.rao")
    _, personal_key = users_and_api_keys.create_api_key(session, admin, owner.user_id, "Asha - steps test")
    session.commit()
    response = client.post("/api/v1/agent-steps", json={"agent": "intake", "step": "pretend"},
                           headers={"Authorization": f"Bearer {personal_key}", "X-Run-Id": "run-x"})
    assert response.status_code == 403 and "agent app" in response.json()["error"]


def test_a_step_needs_its_run_id(client):
    headers = agent_headers(client)
    del headers["X-Run-Id"]
    response = client.post("/api/v1/agent-steps", json={"agent": "intake", "step": "read"}, headers=headers)
    assert response.status_code == 422 and "X-Run-Id" in response.json()["error"]


def test_one_run_reads_as_one_story_in_the_audit_log(client):
    headers = agent_headers(client, run_id="run-b1-story")
    client.post("/api/v1/agent-steps", json={"agent": "intake", "step": "read the invoice"}, headers=headers)
    assert client.get("/api/v1/purchase-orders/PO-1006", headers=headers).status_code == 200
    client.post("/api/v1/agent-steps", json={"agent": "matching", "step": "checked 6 rules"}, headers=headers)
    story = [event[:2] for event in run_events("run-b1-story")]
    assert story == [("agent_step", "agent"), ("api_call", "agent"), ("agent_step", "agent")]


# --------------------------------------------------------------------------- B1.5 ask, never approve; the run's story

def test_an_agent_key_can_never_approve(client):
    headers = agent_headers(client, run_id="run-b1-approve", username="ravi.shah")  # even a Manager's agent key
    pending = client.get("/api/v1/requests?status=pending", headers=headers).json()["results"][0]
    refused = client.post(f"/api/v1/requests/{pending['request_id']}/approve", json={}, headers=headers)
    assert refused.status_code == 403 and "person signed in" in refused.json()["error"]
    ready = client.get("/api/v1/invoices?status=ready_for_approval", headers=headers).json()["results"][0]
    refused = client.post(f"/api/v1/invoices/{ready['invoice_id']}/approve", json={}, headers=headers)
    assert refused.status_code == 403


def test_the_request_page_links_to_the_runs_story_in_the_audit_log(application):
    from tests.procure_to_pay.test_phase5_screens import signed_in
    with database_session() as session:
        agent_request = session.query(ChangeRequest).filter(ChangeRequest.run_id.isnot(None)).first()
        request_id, run_id = agent_request.id, agent_request.run_id
    page = signed_in(application, "ravi.shah").get(f"/approvals/{request_id}").text
    assert f'href="/audit-log?kpi=all&amp;run_id={run_id}"' in page
