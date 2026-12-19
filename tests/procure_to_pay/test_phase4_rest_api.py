"""The REST API (Level 3). Two program keys: the MCP server's key may look up and ASK; only the agent
page's key may approve, reject or read the audit log. Every call names the person it acts for
(X-Acting-As) and gets exactly that person's rights. Problems always come back as {"error", "kind"},
and every call lands in the audit log.
"""

import json

import pytest
from fastapi.testclient import TestClient

from procure_to_pay.database.connection import database_session
from procure_to_pay.documents.document_ingestion import ingest_all_documents
from procure_to_pay.main import create_application
from procure_to_pay.seed_data import company_data as data
from procure_to_pay.services import invoices
from procure_to_pay.settings import ProcureToPaySettings, require_keys
from tests.procure_to_pay.conftest import (
    ANALYST,
    MANAGER,
    PROCUREMENT,
    SECOND_ANALYST,
    acting,
    mcp_headers,
    page_headers,
)

RUN = "api-test-run-1"


@pytest.fixture(scope="module")
def client(company_loaded) -> TestClient:
    ingest_all_documents()
    return TestClient(create_application())


def scenario_invoice(name: str) -> dict:
    """A test invoice as a program would send it: amounts as text."""
    return json.loads(json.dumps(data.SCENARIOS[name]["invoice"], default=str))


def via_mcp(employee_code=ANALYST, run_id=RUN, agent="claude-code") -> dict:
    return mcp_headers(employee_code, **{"X-Run-Id": run_id, "X-Agent-Name": agent})


def record_s1(client, headers) -> dict:
    created = client.post("/api/v1/requests", headers=headers, json={
        "request_type": "record_invoice", "reason": "Matches the PO and GRN exactly.",
        "policy_citations": ["ap-policy.pdf §AP-4.1"],
        "values": {"routing_status": "ready_for_approval", "invoice": scenario_invoice("S1_clean_match")}})
    assert created.status_code == 201, created.text
    return created.json()


# --------------------------------------------------------------------------- starting and who is calling

@pytest.mark.parametrize("mcp_key, page_key", [("", "a-page-key-0123456789"), ("a-mcp-key-0123456789", ""),
                                               ("short", "a-page-key-0123456789"),
                                               ("same-key-0123456789", "same-key-0123456789")])
def test_the_application_refuses_to_start_without_two_good_keys(mcp_key, page_key):
    with pytest.raises(RuntimeError, match="PROCURE_TO_PAY_"):
        require_keys(ProcureToPaySettings(mcp_key=mcp_key, page_key=page_key))


def test_no_key_or_a_wrong_key_means_no_entry(client):
    response = client.get("/api/v1/invoices", headers={"X-Acting-As": ANALYST})
    assert response.status_code == 401 and response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json() == {"error": response.json()["error"], "kind": "invalid_key"}
    wrong = {"Authorization": "Bearer test-mcp-key-0123456789abcdeX", "X-Acting-As": ANALYST}
    assert client.get("/api/v1/invoices", headers=wrong).status_code == 401


@pytest.mark.parametrize("acting_as", [None, "EMP-999"])
def test_every_call_must_name_a_real_person(client, acting_as):
    headers = mcp_headers(ANALYST)
    headers.pop("X-Acting-As") if acting_as is None else headers.update({"X-Acting-As": acting_as})
    response = client.get("/api/v1/invoices", headers=headers)
    assert response.status_code == 403 and response.json()["kind"] == "refused"


def test_the_people_list_offers_every_role(client):
    people = client.get("/api/v1/people", headers=page_headers(MANAGER)).json()["people"]
    assert sorted((person["employee_code"], person["role"]) for person in people) == \
        [("EMP-101", "Procurement"), ("EMP-102", "Analyst"), ("EMP-103", "Analyst"), ("EMP-104", "Manager"),
         ("EMP-105", "Procurement"), ("EMP-106", "Analyst")]


def test_the_mcp_key_can_never_claim_to_be_the_agent_page(client):
    response = client.get("/api/v1/invoices", headers=mcp_headers(MANAGER, **{"X-Channel": "page"}))
    assert response.status_code == 403 and "mcp key may only call as" in response.json()["error"]


def test_the_home_address_points_people_to_the_agent_page(client):
    assert "8200" in client.get("/").json()["people"]


# --------------------------------------------------------------------------- looking things up

def test_lists_come_in_pages_of_at_most_fifty(client):
    page = client.get("/api/v1/invoices", params={"limit": 500}, headers=via_mcp()).json()
    assert page["limit"] == 50 and page["total"] == len(data.INVOICE_HISTORY)
    assert len(page["results"]) == min(50, len(data.INVOICE_HISTORY))


def test_asking_for_a_page_size_never_filters_the_requests(client):
    everything = client.get("/api/v1/requests", headers=page_headers(MANAGER)).json()
    paged = client.get("/api/v1/requests", params={"limit": 50}, headers=page_headers(MANAGER)).json()
    pending = client.get("/api/v1/requests", params={"status": "pending", "limit": 50},
                         headers=page_headers(MANAGER)).json()
    assert paged["total"] == everything["total"] and pending["total"] >= 3
    assert client.get("/api/v1/requests", params={"limit": 2, "offset": 2},
                      headers=page_headers(MANAGER)).json()["offset"] == 2


def test_money_is_exact_text_never_a_rounded_number(client):
    purchase_order = client.get("/api/v1/purchase-orders/PO-1002", headers=via_mcp()).json()
    line = purchase_order["lines"][0]
    assert isinstance(line["unit_price"], str) and line["unit_price"].endswith(".00")
    assert {"received", "invoiced"} <= set(line)


def test_unknown_records_get_a_404_with_a_readable_message(client):
    response = client.get("/api/v1/purchase-orders/PO-9999", headers=via_mcp())
    assert response.status_code == 404 and response.json() == {"error": "There is no purchase order 'PO-9999'.",
                                                                "kind": "not_found"}


def test_every_role_can_look_things_up_with_either_key(client):
    for headers in (mcp_headers(PROCUREMENT), mcp_headers(ANALYST), mcp_headers(MANAGER), page_headers(MANAGER)):
        assert client.get("/api/v1/suppliers", headers=headers).status_code == 200


# --------------------------------------------------------------------------- AC5: asking, and approving on the page

def test_an_agent_asks_and_only_a_manager_on_the_agent_page_approves(client):
    agent = mcp_headers(ANALYST, **{"X-Channel": "agent", "X-Agent-Name": "supervisor", "X-Run-Id": RUN})
    body = record_s1(client, agent)
    assert (body["status"], body["requested_via"], body["agent_name"], body["run_id"]) == \
        ("pending", "agent", "supervisor", RUN)
    approve = f"/api/v1/requests/{body['request_id']}/approve"

    refused = client.post(approve, json={}, headers=via_mcp(MANAGER))  # the MCP key, even acting as the Manager
    assert refused.status_code == 403 and "§AP-2.3" in refused.json()["error"]
    refused = client.post(approve, json={}, headers=page_headers(SECOND_ANALYST))  # the page, but an Analyst
    assert refused.status_code == 403 and "Only a Manager" in refused.json()["error"]

    decided = client.post(approve, json={"note": "Checked"}, headers=page_headers(MANAGER))
    assert decided.status_code == 200 and decided.json()["status"] == "applied"
    assert "APPROVED" in decided.json()["result_summary"]
    audit = client.get("/api/v1/audit-events", params={"event_type": "invoice_approved", "text": "BOS-INV-2041"},
                       headers=page_headers(MANAGER)).json()["results"]
    assert [(line["actor_employee_code"], line["actor_role"], line["channel"]) for line in audit] == \
        [("EMP-104", "Manager", "page")]
    duplicate = client.post("/api/v1/invoices/find-duplicates", json=scenario_invoice("S1_clean_match"),
                            headers=via_mcp()).json()["possible_duplicates"]
    assert duplicate and duplicate[0]["invoice_number"] == "BOS-INV-2041" and duplicate[0]["status"] == "approved"


def test_rejecting_on_the_page_needs_a_reason(client):
    pending = client.get("/api/v1/requests", params={"waiting_for_me": True, "request_type": "create_supplier"},
                         headers=page_headers(MANAGER)).json()["results"][0]
    reject = f"/api/v1/requests/{pending['request_id']}/reject"
    assert client.post(reject, json={}, headers=page_headers(MANAGER)).status_code == 422
    rejected = client.post(reject, json={"note": "Duplicate of SUP-002"}, headers=page_headers(MANAGER))
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"


def test_a_manager_cannot_ask_for_changes(client):
    refused = client.post("/api/v1/requests", headers=via_mcp(MANAGER),
                          json={"request_type": "record_invoice", "values": {}})
    assert refused.status_code == 403 and refused.json()["kind"] == "refused"


def test_business_rules_answer_422_with_a_readable_reason(client):
    response = client.post("/api/v1/requests", headers=via_mcp(PROCUREMENT), json={
        "request_type": "record_goods_receipt",
        "values": {"po_number": "PO-1006", "lines": [{"item_code": "NUT-M8-100", "quantity_received": 30}]}})
    assert response.status_code == 422 and response.json()["kind"] == "rule_failed"
    assert "only 100 were ordered" in response.json()["error"]


def test_removed_kinds_of_request_are_not_valid(client):
    for removed in ("change_supplier_bank_account", "cancel_purchase_order", "pay_me_now"):
        response = client.post("/api/v1/requests", headers=via_mcp(), json={"request_type": removed, "values": {}})
        assert response.status_code == 422 and response.json()["kind"] == "invalid_input"
        assert response.json()["error"].startswith("The request is not valid - request_type:")


def test_removed_endpoints_are_gone(client):
    assert client.get("/api/v1/me", headers=via_mcp()).status_code == 404
    assert client.post("/api/v1/invoices/check", json={}, headers=via_mcp()).status_code in (404, 405)
    assert client.post("/api/v1/invoices/1/approve", json={}, headers=page_headers(MANAGER)).status_code == 404


def test_unexpected_failures_never_show_a_traceback(client, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("database exploded at line 42")

    monkeypatch.setattr(invoices, "search_invoices", broken)
    response = client.get("/api/v1/invoices", headers=via_mcp())
    assert response.status_code == 500 and response.json()["kind"] == "system_error"
    assert "exploded" not in response.text and "reference" in response.json()["error"]


# --------------------------------------------------------------------------- documents

def test_document_search_answers_with_citations(client):
    hits = client.get("/api/v1/documents/search", params={"question": "price tolerance between invoice and PO"},
                      headers=via_mcp()).json()["results"]
    assert "ap-policy.pdf §AP-4.1" in [hit["citation"] for hit in hits]
    price = client.get("/api/v1/suppliers/SUP-002/contract-prices/BLT-M8-100", headers=via_mcp())
    assert price.json()["citation"] == "contract-ironclad.pdf §3.1"
    # the PDF download was for the old Documents screen; the agents quote sections instead
    assert client.get("/api/v1/documents/ap-policy.pdf/file", headers=via_mcp()).status_code == 404


def test_empty_question_gets_a_message_not_a_search(client):
    response = client.get("/api/v1/documents/search", params={"question": "  "}, headers=via_mcp())
    assert response.status_code == 422 and "Type what you are looking for" in response.json()["error"]


# --------------------------------------------------------------------------- the audit log and agent steps

def test_only_the_agent_page_reads_the_audit_log(client):
    assert client.get("/api/v1/audit-events", headers=via_mcp(MANAGER)).status_code == 403
    assert client.get("/api/v1/audit-events", headers=page_headers(ANALYST)).status_code == 200


def test_every_call_is_in_the_audit_log_with_channel_agent_and_run(client):
    run = "api-test-audit-run"
    headers = via_mcp(run_id=run)
    client.get("/api/v1/invoices/999999", headers=headers)  # not found
    client.get("/api/v1/suppliers/SUP-001", headers=headers)  # allowed
    client.post("/api/v1/requests/1/approve", json={}, headers=headers)  # refused: the MCP key
    events = client.get("/api/v1/audit-events", params={"run_id": run, "event_type": "api_call"},
                        headers=page_headers(MANAGER)).json()["results"]
    seen = {(event["action"], event["outcome"]) for event in events}
    assert seen == {("GET /api/v1/invoices/{invoice_id}", "error"), ("GET /api/v1/suppliers/{supplier_id}", "success"),
                    ("POST /api/v1/requests/{request_id}/approve", "refused")}
    assert {(event["channel"], event["agent_name"], event["actor_employee_code"]) for event in events} == \
        {("mcp", "claude-code", "EMP-102")}
    refused = next(event for event in events if event["outcome"] == "refused")
    assert "Only the agent page" in refused["details"]["problem"]


def test_calls_without_a_key_are_audited_too(client):
    client.get("/api/v1/suppliers", headers={"X-Run-Id": "no-key-run"})
    anonymous = client.get("/api/v1/audit-events", params={"text": "GET /api/v1/suppliers", "outcome": "refused"},
                           headers=page_headers(MANAGER)).json()["results"]
    assert any(event["actor_employee_code"] is None for event in anonymous)


def test_the_agent_page_records_steps_of_a_run_and_the_mcp_key_cannot(client):
    step = {"agent": "intake", "step": "read 1 page", "details": {"pages": 1}}
    agent_page = page_headers(ANALYST, **{"X-Channel": "agent", "X-Run-Id": "steps-run"})
    assert client.post("/api/v1/agent-steps", json=step, headers=agent_page).status_code == 201
    assert client.post("/api/v1/agent-steps", json=step,
                       headers=mcp_headers(ANALYST, **{"X-Channel": "agent", "X-Run-Id": "steps-run"})).status_code == 403
    assert client.post("/api/v1/agent-steps", json=step, headers=page_headers(ANALYST)).status_code == 403
    steps = client.get("/api/v1/audit-events", params={"run_id": "steps-run"},
                       headers=page_headers(MANAGER)).json()["results"]
    assert sorted((event["event_type"], event["outcome"]) for event in steps) == \
        [("agent_step", "success"), ("api_call", "refused")]  # the MCP key's refusal is logged too
    recorded = next(event for event in steps if event["event_type"] == "agent_step")
    assert (recorded["agent_name"], recorded["channel"], recorded["action"]) == ("intake", "agent", "read 1 page")


def test_the_audit_log_masks_personal_data(client):
    with database_session() as session:
        assert acting(session, ANALYST).full_name == "Asha Rao"
    client.get("/api/v1/suppliers", params={"text": "Kavya Menon"}, headers=via_mcp(run_id="mask-run"))
    events = client.get("/api/v1/audit-events", params={"run_id": "mask-run"},
                        headers=page_headers(MANAGER)).json()["results"]
    assert events and "Kavya" not in json.dumps(events)
