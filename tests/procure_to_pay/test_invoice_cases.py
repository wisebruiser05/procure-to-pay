"""Cases: one per invoice. A recorded invoice is case 'invoice-<id>'; an invoice still waiting for the
Manager, or rejected, is case 'request-<id>'. A case shows the invoice, its order and receipts, the
agent's checks and its HISTORY: what happened, in plain sentences, in time order, with people's names
masked and no raw API lines. Only the agent page (its key) reads cases, because they include the audit log.
"""

import json
import re

import pytest
from fastapi.testclient import TestClient

from procure_to_pay.main import create_application
from procure_to_pay.seed_data import company_data as data
from tests.procure_to_pay.conftest import ANALYST, MANAGER, PROCUREMENT, mcp_headers, page_headers

STAFF_NAMES = [person["full_name"] for person in data.USERS]
CONTACT_NAMES = [supplier["contact_name"] for supplier in data.SUPPLIERS]
GSTIN = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z]\b")


@pytest.fixture(scope="module")
def client(company_loaded) -> TestClient:
    return TestClient(create_application())


def cases(client, who=MANAGER, **params) -> dict:
    answer = client.get("/api/v1/cases", headers=page_headers(who), params=params)
    assert answer.status_code == 200, answer.text
    return answer.json()


def case(client, key: str, who=MANAGER) -> dict:
    answer = client.get(f"/api/v1/cases/{key}", headers=page_headers(who))
    assert answer.status_code == 200, answer.text
    return answer.json()


def key_of(client, invoice_number: str, status: str | None = None) -> str:
    found = cases(client, text=invoice_number, **({"status": status} if status else {}))["results"]
    return next(row["case_key"] for row in found if row["invoice_number"] == invoice_number)


def history_text(detail: dict) -> str:
    return "\n".join(f"{line['text']} {line.get('detail') or ''} {line.get('who') or ''}" for line in detail["history"])


def test_the_case_list_has_every_invoice_25_to_a_page(client):
    everything = cases(client)
    recorded = len(data.INVOICE_HISTORY)
    waiting = len(data.WAITING_INVOICE_STORIES) + len(data.PENDING_INVOICE_REQUESTS)
    assert everything["total"] == recorded + waiting + len(data.REJECTED_INVOICE_STORIES)
    assert everything["limit"] == 25 and len(everything["results"]) == 25
    latest = [row["last_activity"] for row in everything["results"]]
    assert latest == sorted(latest, reverse=True)
    assert everything["counts"]["waiting"] == waiting and sum(everything["counts"].values()) == everything["total"]
    row = everything["results"][0]
    assert {"case_key", "invoice_number", "supplier_name", "total_amount", "invoice_date", "status", "next_step"} <= row.keys()


@pytest.mark.parametrize("status", ["on_hold", "approved", "duplicate", "exception", "waiting", "rejected"])
def test_the_case_list_filters_by_status(client, status):
    found = cases(client, status=status, limit=50)
    assert found["total"] >= 1 and all(row["status"] == status for row in found["results"])
    prefix = "request-" if status in ("waiting", "rejected") else "invoice-"
    assert all(row["case_key"].startswith(prefix) for row in found["results"])


def test_the_case_list_filters_by_supplier_month_and_text(client):
    shivneri = cases(client, supplier_id="SUP-010", limit=50)["results"]
    assert shivneri and all(row["supplier_name"] == "Shivneri Corrugated Boxes LLP" for row in shivneri)
    november = cases(client, month="2026-11", limit=50)["results"]
    assert november and all(row["invoice_date"].startswith("2026-11") for row in november)
    assert [row["invoice_number"] for row in cases(client, text="GFP-INV-3301")["results"]] == ["GFP-INV-3301"]
    assert client.get("/api/v1/cases", headers=page_headers(MANAGER), params={"month": "December"}).status_code == 422


def test_a_released_invoice_tells_its_whole_story(client):
    number = data.SHOWCASE["released_after_goods_arrived"]
    detail = case(client, key_of(client, number))
    assert detail["status"] == "approved" and detail["invoice"]["invoice_number"] == number
    assert detail["invoice"]["lines"] and len(detail["checks"]) == 5
    assert detail["purchase_order"]["po_number"] == detail["invoice"]["po_number"] and detail["goods_receipts"]
    texts = [line["text"] for line in detail["history"]]
    times = [line["at"] for line in detail["history"]]
    assert times == sorted(times)
    assert texts[0].startswith("Invoice file uploaded by Analyst")
    story = "\n".join(texts)
    for expected in ("Agent read", "Agent proposed: On hold", "Sent for approval", "Goods receipt",
                     "Approved for payment by Manager"):
        assert expected in story, expected
    assert story.index("Agent proposed: On hold") < story.index("Goods receipt") < story.index("Approved for payment")


def test_a_waiting_invoice_is_a_case_the_manager_can_decide(client):
    detail = case(client, key_of(client, "BOS-INV-2160", "waiting"))
    assert detail["status"] == "waiting" and detail["case_key"].startswith("request-")
    assert detail["pending_request"]["request_type"] == "record_invoice"
    assert detail["invoice"]["invoice_number"] == "BOS-INV-2160" and len(detail["checks"]) == 5
    assert "Sent for approval by Analyst" in history_text(detail)


def test_a_rejected_invoice_shows_the_reason(client):
    rejected = cases(client, status="rejected")["results"][0]
    detail = case(client, rejected["case_key"])
    assert detail["status"] == "rejected" and "Rejected by Manager" in history_text(detail)
    assert detail["decision_note"]


@pytest.mark.parametrize("story", list(data.SHOWCASE))
def test_no_history_shows_personal_data_or_raw_api_lines(client, story):
    detail = case(client, key_of(client, data.SHOWCASE[story]))
    shown = history_text(detail)
    assert detail["history"]
    for name in STAFF_NAMES + CONTACT_NAMES:
        assert name not in shown, name
    assert "/api/v1" not in shown and not GSTIN.search(shown) and "model call" not in shown


def test_only_the_agent_page_reads_cases(client):
    assert client.get("/api/v1/cases", headers=mcp_headers(ANALYST)).status_code == 403
    assert client.get("/api/v1/cases/invoice-1", headers=mcp_headers(ANALYST)).status_code == 403
    assert client.get("/api/v1/cases/invoice-999999", headers=page_headers(ANALYST)).status_code == 404
    assert client.get("/api/v1/cases/nonsense", headers=page_headers(ANALYST)).status_code == 404


def test_a_live_run_becomes_a_case_and_then_an_approved_invoice(client):
    """The agent page records the run's steps, the agent sends the request through MCP, the Manager approves."""
    run = "run-0123456789abcdef"
    for agent, step, details in (("supervisor", "file accepted: pdf, 1 page", {"bytes": 52000}),
                                 ("intake", "read 1 page from the PDF text", {"lines": 3, "pages": 1}),
                                 ("intake", "maths proof passed", {"issues": []}),
                                 ("matching", "5 checks, 0 failed", {"po_number": "PO-1001", "failed": []}),
                                 ("supervisor", "proposed: ready for approval", {"rule": "AP-7.1"})):  # as the real Supervisor writes it
        written = client.post("/api/v1/agent-steps", json={"agent": agent, "step": step, "details": details},
                              headers=page_headers(ANALYST, **{"X-Channel": "agent", "X-Run-Id": run}))
        assert written.status_code == 201, written.text
    invoice = json.loads(json.dumps(data.SCENARIOS["S1_clean_match"]["invoice"], default=str))
    sent = client.post("/api/v1/requests", json={
        "request_type": "record_invoice", "reason": "All checks passed.", "policy_citations": ["ap-policy.pdf §AP-7.1"],
        "values": {"routing_status": "ready_for_approval", "invoice": invoice}},
        headers=mcp_headers(ANALYST, **{"X-Channel": "agent", "X-Run-Id": run, "X-Agent-Name": "supervisor"}))
    assert sent.status_code == 201, sent.text
    request_id = sent.json()["request_id"]

    waiting = case(client, f"request-{request_id}")
    assert waiting["status"] == "waiting"
    story = [line["text"] for line in waiting["history"]]
    assert story[0] == "Invoice file uploaded by Analyst A••• R•• (EMP-102): PDF, 1 page" or \
        story[0].startswith("Invoice file uploaded by Analyst")
    assert any(text.startswith("Agent matched it to PO-1001: all 5 checks passed") for text in story)
    assert any(text.startswith("Sent for approval by Analyst") for text in story)
    [proposed] = [line for line in waiting["history"] if line["text"] == "Agent proposed: Ready for approval"]
    assert proposed["detail"] == "ap-policy.pdf §AP-7.1" and proposed["tone"] == "done"

    approved = client.post(f"/api/v1/requests/{request_id}/approve", json={"note": ""}, headers=page_headers(MANAGER))
    assert approved.status_code == 200, approved.text
    moved = case(client, f"request-{request_id}")
    assert moved["case_key"].startswith("invoice-") and moved["status"] == "approved"
    assert "Approved for payment by Manager" in history_text(moved)
    assert history_text(moved).count("Invoice file uploaded") == 1
    assert "/api/v1" not in history_text(moved) and "Asha Rao" not in history_text(moved)


def test_the_dashboard_figures_follow_the_role(client):
    def figures(who):
        answer = client.get("/api/v1/dashboard", headers=page_headers(who))
        assert answer.status_code == 200, answer.text
        return answer.json()

    manager, analyst, buyer = figures(MANAGER), figures(ANALYST), figures(PROCUREMENT)
    assert manager["role"] == "Manager" and manager["tiles"][0]["label"] == "Waiting for me"
    assert manager["tiles"][0]["count"] >= 5
    assert [tile["label"] for tile in analyst["tiles"]] == ["Sent, waiting", "On hold", "Returned to me", "Approved this month"]
    assert [tile["label"] for tile in buyer["tiles"]] == ["Open orders", "Awaiting delivery", "My requests waiting",
                                                          "Blocked suppliers"]
    assert manager["value_by_supplier"] and all(row["total_amount"] for row in manager["value_by_supplier"])
    assert len(manager["recent_cases"]) == 8


def test_a_request_from_an_mcp_client_joins_the_open_case_and_names_the_client(client):
    """Neha asks for the goods receipt from VS Code while GFP-INV-3301 is still on hold: its case shows it at
    once, and says which tool the request came through."""
    asked = client.post("/api/v1/requests", json={
        "request_type": "record_goods_receipt", "reason": "Delivery checked in at Stores - Pune.",
        "values": {"po_number": "PO-1010", "lines": [{"item_code": "CTN-S", "quantity_received": 2000},
                                                     {"item_code": "LBL-SHP-500", "quantity_received": 20}]}},
        headers=mcp_headers(PROCUREMENT, **{"X-Agent-Name": "vscode"}))
    assert asked.status_code == 201, asked.text
    story = history_text(case(client, key_of(client, "GFP-INV-3301", "on_hold")))
    assert "Goods receipt asked by Procurement N••• K••• (EMP-101) through VS Code" in story
