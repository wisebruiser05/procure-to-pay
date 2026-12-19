"""Phase 6: the Procure-to-Pay MCP server. Claude Code, VS Code, Claude Desktop and our agents use the
system through it, with the caller's own API key; the system - not the MCP server - decides what
is allowed.

The MCP client here runs in-process against the real MCP server, which calls the real REST API on
the test database. Nothing is faked.
"""

import anyio
import httpx
import pytest
from mcp import Client

from procure_to_pay.database.connection import database_session
from procure_to_pay.main import create_application
from procure_to_pay.services import users_and_api_keys
from procure_to_pay_mcp.mcp_tools import build_mcp_server
from tests.procure_to_pay.conftest import acting


@pytest.fixture(scope="module")
def keys(company_loaded) -> dict[str, str]:
    from procure_to_pay.documents.document_ingestion import ingest_all_documents

    ingest_all_documents()
    made = {}
    with database_session() as session:
        admin = acting(session, "arjun.nair")
        for username in ("neha.kulkarni", "asha.rao", "ravi.shah"):
            owner = acting(session, username)
            made[username] = users_and_api_keys.create_api_key(session, admin, owner.user_id, f"{username} mcp")[1]
    return made


@pytest.fixture(scope="module")
def system(company_loaded):
    """The real Procure-to-Pay application, reached in-process instead of over the network."""
    return httpx.ASGITransport(app=create_application())


def call(system, api_key: str | None, tool: str, arguments: dict) -> tuple[bool, str]:
    """Call one MCP tool as a client would; returns (is_error, text)."""
    async def go():
        server = build_mcp_server(api_base_url="http://procure-to-pay", stdio_api_key=api_key, http_transport=system)
        async with Client(server) as client:
            result = await client.call_tool(tool, arguments)
        return result.is_error, "\n".join(part.text for part in result.content if hasattr(part, "text"))

    return anyio.run(go)


def test_a_look_up_tool_answers_with_the_systems_record(system, keys):
    is_error, text = call(system, keys["asha.rao"], "get_purchase_order", {"po_number": "PO-1006"})
    assert not is_error, text
    assert "PO-1006" in text and "NUT-M8-100" in text


def test_a_refusal_reaches_the_client_as_refused_with_the_systems_reason(system):
    is_error, text = call(system, None, "get_purchase_order", {"po_number": "PO-1006"})
    assert is_error
    assert text.startswith("REFUSED: A valid API key is needed")


def test_a_missing_record_reaches_the_client_as_error_with_the_systems_message(system, keys):
    is_error, text = call(system, keys["asha.rao"], "get_purchase_order", {"po_number": "PO-9999"})
    assert is_error and text == "ERROR: There is no purchase order 'PO-9999'."


def test_when_the_system_is_down_the_client_gets_a_clear_error_not_a_crash():
    async def go():
        server = build_mcp_server(api_base_url="http://127.0.0.1:9", stdio_api_key="p2p_any")
        async with Client(server) as client:
            return await client.call_tool("get_purchase_order", {"po_number": "PO-1006"})

    result = anyio.run(go)
    assert result.is_error
    assert result.content[0].text.startswith("ERROR: The Procure-to-Pay system could not be reached")


def test_calls_through_the_mcp_server_are_audited_as_the_mcp_channel(system, keys):
    from procure_to_pay.audit.audit_log import search_events

    call(system, keys["asha.rao"], "get_purchase_order", {"po_number": "PO-1007"})
    with database_session() as session:
        events = search_events(session, acting(session, "ravi.shah"), event_type="api_call", text="PO-1007")["results"]
    assert events and events[0]["channel"] == "mcp" and events[0]["actor_employee_code"] == "EMP-102"


def test_over_http_each_callers_own_key_and_run_are_forwarded_never_the_servers():
    from procure_to_pay_mcp.mcp_tools import headers_for_system

    incoming = {"authorization": "Bearer p2p_callers-own-key", "x-agent-name": "claude-code", "x-run-id": "run-42",
                "cookie": "not-forwarded"}
    sent = headers_for_system(incoming, stdio_api_key="p2p_servers-key")
    assert sent == {"Authorization": "Bearer p2p_callers-own-key", "X-Channel": "mcp", "X-Agent-Name": "claude-code",
                    "X-Run-Id": "run-42"}


def test_over_stdio_the_key_from_the_environment_is_used():
    from procure_to_pay_mcp.mcp_tools import headers_for_system

    assert headers_for_system(None, stdio_api_key="p2p_local-key") == {"Authorization": "Bearer p2p_local-key",
                                                                        "X-Channel": "mcp"}


AGREED_TOOLS = {
    "who_am_i", "search_suppliers", "get_supplier", "search_purchase_orders", "get_purchase_order",
    "get_goods_receipts", "search_invoices", "get_invoice", "find_duplicate_invoices", "check_invoice",
    "list_requests", "get_request", "search_documents", "get_document_section", "get_contract_price",
    "request_record_invoice", "request_invoice_status_update", "request_new_supplier", "request_supplier_update",
    "request_bank_change", "request_new_purchase_order", "request_cancel_purchase_order",
    "request_close_purchase_order", "request_goods_receipt",
}


def test_the_tools_are_exactly_the_agreed_set_and_none_can_approve():
    async def go():
        async with Client(build_mcp_server(api_base_url="http://unused")) as client:
            return await client.list_tools()

    tools = anyio.run(go).tools
    assert {tool.name for tool in tools} == AGREED_TOOLS
    assert not [tool.name for tool in tools if "approve" in tool.name or "decide" in tool.name]
    assert all(len(tool.description or "") > 30 for tool in tools), "every tool explains itself to the model"


def scenario_invoice(name: str) -> dict:
    import json

    from procure_to_pay.seed_data import company_data

    return json.loads(json.dumps(company_data.SCENARIOS[name]["invoice"], default=str))


LOOK_UPS = [
    ("who_am_i", {}, '"role": "Analyst"'),
    ("search_suppliers", {"text": "Ironclad"}, "SUP-002"),
    ("get_supplier", {"supplier_id": "SUP-002"}, "BLT-M8-100"),
    ("search_purchase_orders", {"supplier_id": "SUP-002"}, "PO-"),
    ("get_goods_receipts", {"po_number": "PO-1006"}, "received_by_item"),
    ("search_invoices", {"status": "on_hold"}, '"status": "on_hold"'),
    ("get_invoice", {"invoice_id": 1}, "check_results"),
    ("list_requests", {"waiting_for_me": True}, '"results"'),
    ("get_request", {"request_id": 1}, "request_type"),
    ("search_documents", {"question": "How far may the invoice price differ from the PO price?"},
     "ap-policy.pdf §AP-4.1"),
    ("get_document_section", {"file_name": "ap-policy.pdf", "section_id": "AP-4.1"}, "2%"),
    ("get_contract_price", {"supplier_id": "SUP-002", "item_code": "BLT-M8-100"}, "1200.00"),
]


@pytest.mark.parametrize("tool, arguments, expected", LOOK_UPS, ids=[tool for tool, _, _ in LOOK_UPS])
def test_every_look_up_tool_returns_the_systems_answer(system, keys, tool, arguments, expected):
    is_error, text = call(system, keys["asha.rao"], tool, arguments)
    assert not is_error, text
    assert expected in text


def test_checking_an_invoice_gives_the_policy_status_and_records_nothing(system, keys):
    is_error, text = call(system, keys["asha.rao"], "check_invoice", {"invoice": scenario_invoice("S2_price_plus_5pct")})
    assert not is_error and '"status_the_policy_demands": "on_hold"' in text
    is_error, text = call(system, keys["asha.rao"], "find_duplicate_invoices",
                          {"invoice": scenario_invoice("S2_price_plus_5pct")})
    assert not is_error and '"possible_duplicates": []' in text


def test_a_request_tool_creates_a_request_that_waits_for_a_person(system, keys):
    is_error, text = call(system, keys["asha.rao"], "request_record_invoice", {
        "invoice": scenario_invoice("S1_clean_match"), "routing_status": "ready_for_approval",
        "reason": "Matches PO and GRN exactly.", "policy_citations": ["ap-policy.pdf §AP-4.1"]})
    assert not is_error, text
    assert '"status": "pending"' in text and '"requested_via": "mcp"' in text
    assert "Waiting for approval by a person" in text


def test_a_role_cannot_use_another_roles_request_tool(system, keys):
    is_error, text = call(system, keys["neha.kulkarni"], "request_record_invoice", {
        "invoice": scenario_invoice("S1_clean_match"), "routing_status": "ready_for_approval", "reason": "x"})
    assert is_error and text.startswith("REFUSED: ")


def test_a_broken_rule_comes_back_with_the_policy_reference(system, keys):
    is_error, text = call(system, keys["neha.kulkarni"], "request_goods_receipt", {
        "po_number": "PO-1006", "lines": [{"item_code": "NUT-M8-100", "quantity_received": "500"}],
        "reason": "Delivered today"})
    assert is_error and text.startswith("ERROR: ") and "§PR-5.2" in text


def request_tool_answer(system, keys, username, tool, arguments) -> dict:
    import json

    is_error, text = call(system, keys[username], tool, arguments)
    assert not is_error, text
    return json.loads(text)


def test_each_procurement_request_tool_asks_for_the_right_change(system, keys):
    asked = {
        "request_supplier_update": {"supplier_id": "SUP-002", "changes": {"contact_name": "Kavita Deshmukh"},
                                    "reason": "New sales contact"},
        "request_bank_change": {"supplier_id": "SUP-002", "bank_name": "State Bank of India, Thane",
                                "bank_account_number": "38012345678", "bank_ifsc": "SBIN0001234",
                                "verification": {"called_by": "Neha Kulkarni", "phone_number": "+91 99001 44556",
                                                 "called_at": "2026-12-18T15:00:00+05:30", "notes": "Confirmed"},
                                "reason": "Supplier moved banks"},
        "request_new_purchase_order": {"supplier_id": "SUP-002", "lines": [{"item_code": "BLT-M8-100", "quantity": 10}],
                                       "reason": "Monthly stock"},
        "request_close_purchase_order": {"po_number": "PO-1006", "reason": "Last 20 nuts will not come"},
    }
    expected_type = {"request_supplier_update": "update_supplier", "request_bank_change": "change_supplier_bank_account",
                     "request_new_purchase_order": "create_purchase_order",
                     "request_close_purchase_order": "close_purchase_order"}
    for tool, arguments in asked.items():
        request = request_tool_answer(system, keys, "neha.kulkarni", tool, arguments)
        assert (request["request_type"], request["status"]) == (expected_type[tool], "pending"), tool


def test_request_tools_reach_the_rule_they_are_named_for(system, keys):
    from procure_to_pay.seed_data import company_data

    is_error, text = call(system, keys["neha.kulkarni"], "request_cancel_purchase_order",
                          {"po_number": "PO-1006", "reason": "not needed"})
    assert is_error and "close it instead" in text
    wrong_check_digit = {**company_data.PENDING_NEW_SUPPLIER, "id": None, "name": "Test Fasteners",
                         "gstin": company_data.PENDING_NEW_SUPPLIER["gstin"][:-1] + "0"}
    is_error, text = call(system, keys["neha.kulkarni"], "request_new_supplier",
                          {"supplier": wrong_check_digit, "reason": "New source"})
    assert is_error and text.startswith("ERROR: ") and "GSTIN" in text
    on_hold = request_tool_answer(system, keys, "asha.rao", "search_invoices", {"status": "on_hold"})["results"][0]
    is_error, text = call(system, keys["asha.rao"], "request_invoice_status_update",
                          {"invoice_id": on_hold["invoice_id"], "new_status": "approved", "reason": "Looks fine"})
    assert is_error and "Only a Manager" in text


# --------------------------------------------------------------------------- the MCP server over HTTP (port 8100)

def over_http(system, headers: dict, tool: str, arguments: dict, environment: dict | None = None,
              host: str = "localhost:8100"):
    """Connect the way Claude Code or VS Code does: MCP over HTTP with the client's own headers."""
    import httpx2
    from mcp.client.streamable_http import streamable_http_client

    from procure_to_pay_mcp.run_mcp_server import McpServerSettings, build_http_app

    settings = McpServerSettings.from_environment({"PROCURE_TO_PAY_API_URL": "http://procure-to-pay", **(environment or {})})
    app = build_http_app(settings, http_transport=system)

    async def go():
        async with app.router.lifespan_context(app):
            http = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=f"http://{host}",
                                      headers=headers)
            async with Client(streamable_http_client(f"http://{host}/mcp", http_client=http)) as client:
                result = await client.call_tool(tool, arguments)
        return result.is_error, result.content[0].text

    return anyio.run(go)


def test_over_http_the_callers_own_key_and_agent_name_reach_the_system(system, keys):
    is_error, text = over_http(system, {"Authorization": f"Bearer {keys['asha.rao']}", "X-Agent-Name": "claude-code",
                                        "X-Run-Id": "run-http-1"}, "who_am_i", {})
    assert not is_error and "Asha Rao" in text
    from procure_to_pay.audit.audit_log import search_events

    with database_session() as session:
        event = search_events(session, acting(session, "ravi.shah"), run_id="run-http-1")["results"][0]
    assert (event["channel"], event["agent_name"]) == ("mcp", "claude-code")


def test_over_http_a_caller_without_a_key_is_refused_even_if_the_server_has_one(system, keys):
    is_error, text = over_http(system, {}, "who_am_i", {}, environment={"PROCURE_TO_PAY_API_KEY": keys["ravi.shah"]})
    assert is_error and text.startswith("REFUSED: A valid API key is needed")


def test_over_http_requests_for_an_unknown_host_are_turned_away():
    from starlette.testclient import TestClient

    from procure_to_pay_mcp.run_mcp_server import McpServerSettings, build_http_app

    app = build_http_app(McpServerSettings.from_environment({}))
    with TestClient(app, base_url="http://attacker.example") as client:
        answer_ = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                              headers={"Accept": "application/json, text/event-stream"})
    assert answer_.status_code == 421


def test_the_mcp_server_reports_its_health():
    from starlette.testclient import TestClient

    from procure_to_pay_mcp.run_mcp_server import McpServerSettings, build_http_app

    with TestClient(build_http_app(McpServerSettings.from_environment({})), base_url="http://localhost:8100") as client:
        assert client.get("/health").json() == {"status": "ok", "service": "procure-to-pay-mcp"}


def test_settings_come_from_the_environment():
    from procure_to_pay_mcp.run_mcp_server import McpServerSettings

    settings = McpServerSettings.from_environment({
        "PROCURE_TO_PAY_API_URL": "http://procure-to-pay:8000/", "PROCURE_TO_PAY_API_KEY": "p2p_x",
        "PROCURE_TO_PAY_MCP_PORT": "9100", "PROCURE_TO_PAY_MCP_ALLOWED_HOSTS": "mcp.acme.example"})
    assert settings.api_url == "http://procure-to-pay:8000" and settings.stdio_api_key == "p2p_x"
    assert settings.port == 9100 and "mcp.acme.example" in settings.allowed_hosts
    assert "procure-to-pay-mcp:*" in settings.allowed_hosts and "localhost:*" in settings.allowed_hosts
    default = McpServerSettings.from_environment({})
    assert (default.api_url, default.port, default.stdio_api_key) == ("http://localhost:8000", 8100, None)
