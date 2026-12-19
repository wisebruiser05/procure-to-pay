"""Phase 4: the REST API. A program acts with its owner's API key and gets exactly the owner's rights,
can only ASK for changes (never approve), always gets {"error": ...} when something is wrong, and
every call lands in the audit log.
"""

import json

import pytest
from fastapi.testclient import TestClient

from procure_to_pay.database.connection import database_session
from procure_to_pay.documents.document_ingestion import ingest_all_documents
from procure_to_pay.main import create_application
from procure_to_pay.seed_data import company_data as data
from procure_to_pay.services import change_requests, invoices, users_and_api_keys
from tests.procure_to_pay.conftest import DEMO_PASSWORD, acting

RUN = "api-test-run-1"


@pytest.fixture(scope="module")
def keys(company_loaded) -> dict[str, str]:
    """A personal API key for four demo people, made by the Admin as on the screens."""
    ingest_all_documents()
    made = {}
    with database_session() as session:
        admin = acting(session, "arjun.nair")
        for username in ("neha.kulkarni", "asha.rao", "ravi.shah", "arjun.nair"):
            owner = acting(session, username)
            made[username] = users_and_api_keys.create_api_key(session, admin, owner.user_id, f"{username} tests")[1]
    return made


@pytest.fixture(scope="module")
def client(keys) -> TestClient:
    return TestClient(create_application())


def scenario_invoice(name: str) -> dict:
    """A test invoice as a program would send it: amounts as text."""
    return json.loads(json.dumps(data.SCENARIOS[name]["invoice"], default=str))


def as_program(keys, username, channel="mcp", agent="claude-code", run_id=RUN) -> dict:
    headers = {"Authorization": f"Bearer {keys[username]}", "X-Channel": channel, "X-Run-Id": run_id}
    return headers | ({"X-Agent-Name": agent} if agent else {})


# --------------------------------------------------------------------------- who is calling

def test_no_key_means_no_entry(client):
    response = client.get("/api/v1/invoices")
    assert response.status_code == 401 and response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json() == {"error": response.json()["error"], "kind": "not_signed_in"}
    assert client.get("/api/v1/invoices", headers={"Authorization": "Bearer p2p_wrong"}).status_code == 401


def test_the_key_decides_who_the_program_is(client, keys):
    me = client.get("/api/v1/me", headers=as_program(keys, "asha.rao")).json()
    assert (me["full_name"], me["role"], me["channel"], me["agent_name"], me["run_id"]) == \
        ("Asha Rao", "Analyst", "mcp", "claude-code", RUN)
    assert me["may_ask_for"] == ["record_invoice", "update_invoice_status"]
    assert me["may_approve_through_this_key"] is False


def test_a_program_can_never_claim_to_be_a_person_on_screen(client, keys):
    response = client.get("/api/v1/me", headers=as_program(keys, "ravi.shah", channel="screen"))
    assert response.status_code == 422 and "X-Channel" in response.json()["error"]


def test_revoked_key_stops_working_at_once(client, keys):
    with database_session() as session:
        admin = acting(session, "arjun.nair")
        api_key, full_key = users_and_api_keys.create_api_key(session, admin, acting(session, "asha.rao").user_id, "x")
    assert client.get("/api/v1/me", headers={"Authorization": f"Bearer {full_key}"}).status_code == 200
    with database_session() as session:
        users_and_api_keys.revoke_api_key(session, acting(session, "arjun.nair"), api_key.id)
    assert client.get("/api/v1/me", headers={"Authorization": f"Bearer {full_key}"}).status_code == 401


# --------------------------------------------------------------------------- looking things up

def test_lists_come_in_pages_of_at_most_fifty(client, keys):
    page = client.get("/api/v1/invoices", params={"limit": 500}, headers=as_program(keys, "asha.rao")).json()
    assert page["limit"] == 50 and page["total"] == len(data.INVOICE_HISTORY) and len(page["results"]) == 34
    second = client.get("/api/v1/invoices", params={"limit": 20, "offset": 20}, headers=as_program(keys, "asha.rao"))
    assert len(second.json()["results"]) == 14


def test_money_is_exact_text_never_a_rounded_number(client, keys):
    purchase_order = client.get("/api/v1/purchase-orders/PO-1002", headers=as_program(keys, "neha.kulkarni")).json()
    line = purchase_order["lines"][0]
    assert isinstance(line["unit_price"], str) and line["unit_price"].endswith(".00")
    assert {"received", "invoiced"} <= set(line)


def test_unknown_records_get_a_404_with_a_readable_message(client, keys):
    response = client.get("/api/v1/purchase-orders/PO-9999", headers=as_program(keys, "asha.rao"))
    assert response.status_code == 404 and response.json() == {"error": "There is no purchase order 'PO-9999'.",
                                                                "kind": "not_found"}


def test_admin_key_cannot_read_business_records_but_can_read_the_audit_log(client, keys):
    assert client.get("/api/v1/suppliers", headers=as_program(keys, "arjun.nair")).status_code == 403
    assert client.get("/api/v1/audit-events", headers=as_program(keys, "arjun.nair")).status_code == 200


def test_checking_an_invoice_records_nothing(client, keys):
    response = client.post("/api/v1/invoices/check", json=scenario_invoice("S2_price_plus_5pct"),
                           headers=as_program(keys, "asha.rao"))
    result = response.json()
    assert result["status_the_policy_demands"] == "on_hold" and result["deciding_rule"].startswith("ap-policy.pdf §")
    assert {card["key"] for card in result["checks"]} == {"three_way_match", "quantities", "arithmetic", "gst",
                                                          "duplicates", "supplier_status"}
    with database_session() as session:
        assert invoices.search_invoices(session, acting(session, "asha.rao"), text="ICP-INV-7710")["total"] == 0


# --------------------------------------------------------------------------- asking for changes, never approving

def test_agent_asks_to_record_an_invoice_and_only_a_person_can_approve(client, keys):
    request = {"request_type": "record_invoice", "reason": "Matches the PO and GRN exactly.",
               "policy_citations": ["ap-policy.pdf §AP-4.1"],
               "values": {"routing_status": "ready_for_approval", "invoice": scenario_invoice("S1_clean_match")}}
    with database_session() as session:  # the agent works with Asha's agent app sign-in key
        agent_key = users_and_api_keys.issue_agent_key(session, "asha.rao", DEMO_PASSWORD)[1]
    agent = {"Authorization": f"Bearer {agent_key}", "X-Agent-Name": "intake", "X-Run-Id": RUN}
    created = client.post("/api/v1/requests", json=request, headers=agent)
    assert created.status_code == 201
    body = created.json()
    assert (body["status"], body["requested_via"], body["agent_name"], body["run_id"]) == \
        ("pending", "agent", "intake", RUN)
    assert "ap-policy.pdf §AP-4.1" in body["policy_citations"]

    for username in ("asha.rao", "ravi.shah"):  # not the requester, and not even a Manager, through a key
        refused = client.post(f"/api/v1/requests/{body['request_id']}/approve", json={},
                              headers=as_program(keys, username))
        assert refused.status_code == 403 and "person signed in" in refused.json()["error"]

    with database_session() as session:  # a second person, on the screens
        decided = change_requests.decide_request(session, acting(session, "vikram.joshi"), body["request_id"], True)
        assert decided.status == "applied"
    duplicate = client.post("/api/v1/invoices/find-duplicates", json=scenario_invoice("S1_clean_match"),
                            headers=as_program(keys, "asha.rao")).json()["possible_duplicates"]
    assert duplicate and duplicate[0]["invoice_number"] == "BOS-INV-2041"


def test_no_key_can_approve_an_invoice_for_payment(client, keys):
    with database_session() as session:
        invoice_id = invoices.search_invoices(session, acting(session, "ravi.shah"),
                                              text="DSG/26-27/121")["results"][0]["invoice_id"]
    refused = client.post(f"/api/v1/invoices/{invoice_id}/approve", json={"note": "ok"},
                          headers=as_program(keys, "ravi.shah"))
    assert refused.status_code == 403 and "§AP-2.3" in refused.json()["error"]


def test_a_role_cannot_ask_for_another_roles_changes(client, keys):
    refused = client.post("/api/v1/requests", headers=as_program(keys, "neha.kulkarni"),
                          json={"request_type": "record_invoice", "values": {}})
    assert refused.status_code == 403 and refused.json()["kind"] == "refused"


def test_business_rules_answer_422_with_the_policy_reference(client, keys):
    response = client.post("/api/v1/requests", headers=as_program(keys, "neha.kulkarni"), json={
        "request_type": "record_goods_receipt",
        "values": {"po_number": "PO-1006", "lines": [{"item_code": "NUT-M8-100", "quantity_received": 30}]}})
    assert response.status_code == 422 and response.json()["kind"] == "rule_failed"
    assert "§PR-5.2" in response.json()["error"]


def test_malformed_calls_get_a_readable_message(client, keys):
    response = client.post("/api/v1/requests", headers=as_program(keys, "asha.rao"),
                           json={"request_type": "pay_me_now", "values": {}})
    assert response.status_code == 422 and response.json()["kind"] == "invalid_input"
    assert response.json()["error"].startswith("The request is not valid - request_type:")


def test_unexpected_failures_never_show_a_traceback(client, keys, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("database exploded at line 42")

    monkeypatch.setattr(invoices, "search_invoices", broken)
    response = client.get("/api/v1/invoices", headers=as_program(keys, "asha.rao"))
    assert response.status_code == 500 and response.json()["kind"] == "system_error"
    assert "exploded" not in response.text and "reference" in response.json()["error"]


# --------------------------------------------------------------------------- documents

def test_document_search_answers_with_citations(client, keys):
    hits = client.get("/api/v1/documents/search", params={"question": "price tolerance between invoice and PO"},
                      headers=as_program(keys, "asha.rao")).json()["results"]
    assert "ap-policy.pdf §AP-4.1" in [hit["citation"] for hit in hits]
    price = client.get("/api/v1/suppliers/SUP-002/contract-prices/BLT-M8-100", headers=as_program(keys, "asha.rao"))
    assert price.json()["citation"] == "contract-ironclad.pdf §3.1"
    pdf = client.get("/api/v1/documents/ap-policy.pdf/file", headers=as_program(keys, "asha.rao"))
    assert pdf.headers["content-type"] == "application/pdf" and pdf.content.startswith(b"%PDF")


def test_empty_question_gets_a_message_not_a_search(client, keys):
    response = client.get("/api/v1/documents/search", params={"question": "  "}, headers=as_program(keys, "asha.rao"))
    assert response.status_code == 422 and "Type what you are looking for" in response.json()["error"]


# --------------------------------------------------------------------------- the audit log

def test_every_call_is_in_the_audit_log_with_channel_agent_and_run(client, keys):
    run = "api-test-audit-run"
    headers = as_program(keys, "asha.rao", run_id=run)
    client.get("/api/v1/invoices/999999", headers=headers)  # not found
    client.get("/api/v1/suppliers/SUP-001", headers=headers)  # allowed
    client.post("/api/v1/requests/1/approve", json={}, headers=headers)  # refused
    events = client.get("/api/v1/audit-events", params={"run_id": run, "event_type": "api_call"},
                        headers=as_program(keys, "ravi.shah")).json()["results"]
    seen = {(event["action"], event["outcome"]) for event in events}
    assert seen == {("GET /api/v1/invoices/{invoice_id}", "error"), ("GET /api/v1/suppliers/{supplier_id}", "success"),
                    ("POST /api/v1/requests/{request_id}/approve", "refused")}
    assert {(event["channel"], event["agent_name"], event["actor_employee_code"]) for event in events} == \
        {("mcp", "claude-code", "EMP-102")}
    refused = next(event for event in events if event["outcome"] == "refused")
    assert "person signed in" in refused["details"]["problem"]


def test_calls_without_a_key_are_audited_too(client, keys):
    client.get("/api/v1/suppliers", headers={"X-Run-Id": "no-key-run"})
    events = client.get("/api/v1/audit-events", params={"run_id": "no-key-run"},
                        headers=as_program(keys, "ravi.shah")).json()["results"]
    assert events == [] or all(event["outcome"] == "refused" for event in events)
    anonymous = client.get("/api/v1/audit-events", params={"text": "GET /api/v1/suppliers", "outcome": "refused"},
                           headers=as_program(keys, "ravi.shah")).json()["results"]
    assert any(event["actor_employee_code"] is None for event in anonymous)
