"""The Procure-to-Pay MCP server (Level 3). Claude Code, VS Code, Claude Desktop and our agents use the
system through it with the MCP key, acting for one person; the system - not the MCP server - decides
what that person may do. 19 tools: 12 look-ups and 7 requests; none can approve.

The MCP client here runs in-process against the real MCP server, which calls the real REST API on
the test database. Nothing is faked.
"""

import json

import anyio
import httpx
import pytest
from mcp import Client

from procure_to_pay.database.connection import database_session
from procure_to_pay.main import create_application
from procure_to_pay.seed_data import company_data
from procure_to_pay_mcp.mcp_tools import build_mcp_server, headers_for_system
from tests.procure_to_pay.conftest import ANALYST, MANAGER, PROCUREMENT, TEST_MCP_KEY, TEST_PAGE_KEY, acting


@pytest.fixture(scope="module")
def system(company_loaded):
    """The real Procure-to-Pay application, reached in-process instead of over the network."""
    from procure_to_pay.documents.document_ingestion import ingest_all_documents

    ingest_all_documents()
    return httpx.ASGITransport(app=create_application())


def call(system, acting_as: str | None, tool: str, arguments: dict, key: str | None = TEST_MCP_KEY) -> tuple[bool, str]:
    """Call one MCP tool as a local (stdio) client would; returns (is_error, text)."""
    async def go():
        server = build_mcp_server(api_base_url="http://procure-to-pay", stdio_key=key, stdio_acting_as=acting_as,
                                  http_transport=system)
        async with Client(server) as client:
            result = await client.call_tool(tool, arguments)
        return result.is_error, "\n".join(part.text for part in result.content if hasattr(part, "text"))

    return anyio.run(go)


def answer_of(system, acting_as, tool, arguments) -> dict:
    is_error, text = call(system, acting_as, tool, arguments)
    assert not is_error, text
    return json.loads(text)


def scenario_invoice(name: str) -> dict:
    return json.loads(json.dumps(company_data.SCENARIOS[name]["invoice"], default=str))


# --------------------------------------------------------------------------- the tools

AGREED_TOOLS = {
    "search_suppliers", "get_supplier", "search_purchase_orders", "get_purchase_order", "get_goods_receipts",
    "search_invoices", "get_invoice", "find_duplicate_invoices", "list_requests", "search_documents",
    "get_document_section", "get_contract_price",
    "request_new_supplier", "request_supplier_status", "request_new_purchase_order",
    "request_purchase_order_status", "request_goods_receipt", "request_record_invoice", "request_invoice_status",
}


def test_the_tools_are_exactly_the_agreed_nineteen_and_none_can_approve():
    async def go():
        async with Client(build_mcp_server(api_base_url="http://unused")) as client:
            return await client.list_tools()

    tools = anyio.run(go).tools
    assert {tool.name for tool in tools} == AGREED_TOOLS and len(tools) == 19
    assert not [tool.name for tool in tools if "approve" in tool.name or "decide" in tool.name or "reject" in tool.name]
    assert all(len(tool.description or "") > 30 for tool in tools), "every tool explains itself to the model"


LOOK_UPS = [
    ("search_suppliers", {"text": "Ironclad"}, "SUP-002"),
    ("get_supplier", {"supplier_id": "SUP-002"}, "BLT-M8-100"),
    ("search_purchase_orders", {"supplier_id": "SUP-002"}, "PO-"),
    ("get_purchase_order", {"po_number": "PO-1006"}, "NUT-M8-100"),
    ("get_goods_receipts", {"po_number": "PO-1006"}, "received_by_item"),
    ("search_invoices", {"status": "on_hold"}, '"status": "on_hold"'),
    ("get_invoice", {"invoice_id": 1}, "policy_citations"),
    ("find_duplicate_invoices", {"invoice": scenario_invoice("S2_price_plus_5pct")}, '"possible_duplicates": []'),
    ("list_requests", {"status": "pending"}, '"results"'),
    ("search_documents", {"question": "How far may the invoice price differ from the PO price?"},
     "ap-policy.pdf §AP-4.1"),
    ("get_document_section", {"file_name": "ap-policy.pdf", "section_id": "AP-4.1"}, "2%"),
    ("get_contract_price", {"supplier_id": "SUP-002", "item_code": "BLT-M8-100"}, "1200.00"),
]


@pytest.mark.parametrize("tool, arguments, expected", LOOK_UPS, ids=[tool for tool, _, _ in LOOK_UPS])
@pytest.mark.parametrize("person", [PROCUREMENT, ANALYST, MANAGER])
def test_every_role_can_use_every_look_up_tool(system, person, tool, arguments, expected):
    is_error, text = call(system, person, tool, arguments)
    assert not is_error, text
    assert expected in text


# --------------------------------------------------------------------------- refusals and errors

def test_without_the_key_the_client_is_refused_with_the_systems_reason(system):
    is_error, text = call(system, ANALYST, "get_purchase_order", {"po_number": "PO-1006"}, key=None)
    assert is_error and text.startswith("REFUSED: Send the MCP server's or the agent page's key")


def test_without_a_person_the_client_is_refused(system):
    is_error, text = call(system, None, "get_purchase_order", {"po_number": "PO-1006"})
    assert is_error and text.startswith("REFUSED: Say who you are acting as")


def test_a_missing_record_reaches_the_client_as_error_with_the_systems_message(system):
    is_error, text = call(system, ANALYST, "get_purchase_order", {"po_number": "PO-9999"})
    assert is_error and text == "ERROR: There is no purchase order 'PO-9999'."


def test_when_the_system_is_down_the_client_gets_a_clear_error_not_a_crash():
    async def go():
        server = build_mcp_server(api_base_url="http://127.0.0.1:9", stdio_key="any", stdio_acting_as=ANALYST)
        async with Client(server) as client:
            return await client.call_tool("get_purchase_order", {"po_number": "PO-1006"})

    result = anyio.run(go)
    assert result.is_error
    assert result.content[0].text.startswith("ERROR: The Procure-to-Pay system could not be reached")


def test_calls_through_the_mcp_server_are_audited_as_the_mcp_channel(system):
    from procure_to_pay.audit.audit_log import search_events

    call(system, ANALYST, "get_purchase_order", {"po_number": "PO-1007"})
    with database_session() as session:
        events = search_events(session, acting(session, MANAGER), event_type="api_call", text="PO-1007")["results"]
    assert events and events[0]["channel"] == "mcp" and events[0]["actor_employee_code"] == ANALYST


# --------------------------------------------------------------------------- asking for changes

def test_an_invoice_request_waits_for_the_manager_on_the_agent_page(system):
    is_error, text = call(system, ANALYST, "request_record_invoice", {
        "invoice": scenario_invoice("S1_clean_match"), "routing_status": "ready_for_approval",
        "reason": "Matches PO and GRN exactly.", "policy_citations": ["ap-policy.pdf §AP-4.1"]})
    assert not is_error, text
    assert '"status": "pending"' in text and '"requested_via": "mcp"' in text
    assert "Manager's approval on the agent page" in text


@pytest.mark.parametrize("person, tool, arguments", [
    (MANAGER, "request_new_purchase_order",
     {"supplier_id": "SUP-002", "lines": [{"item_code": "BLT-M8-100", "quantity": 10}], "reason": "x"}),
    (ANALYST, "request_new_purchase_order",
     {"supplier_id": "SUP-002", "lines": [{"item_code": "BLT-M8-100", "quantity": 10}], "reason": "x"}),
    (PROCUREMENT, "request_record_invoice",
     {"invoice": scenario_invoice("S1_clean_match"), "routing_status": "ready_for_approval", "reason": "x"}),
])
def test_a_role_cannot_use_another_roles_request_tool(system, person, tool, arguments):
    is_error, text = call(system, person, tool, arguments)
    assert is_error and text.startswith("REFUSED: ")


def test_a_broken_rule_comes_back_as_error_with_the_reason(system):
    is_error, text = call(system, PROCUREMENT, "request_goods_receipt", {
        "po_number": "PO-1006", "lines": [{"item_code": "NUT-M8-100", "quantity_received": "500"}],
        "reason": "Delivered today"})
    assert is_error and text.startswith("ERROR: ") and "only 100 were ordered" in text


def test_each_request_tool_asks_for_the_change_it_is_named_for(system):
    asked = [
        (PROCUREMENT, "request_new_supplier", {"supplier": {
            **company_data.PENDING_NEW_SUPPLIER, "id": None, "name": "Deccan Test Fasteners Pvt Ltd",
            "gstin": "27AAECD1234F1Z5", "pan": "AAECD1234F"}, "reason": "New source"}, "create_supplier"),
        (PROCUREMENT, "request_supplier_status", {"supplier_id": "SUP-002", "new_status": "blocked",
                                                  "status_reason": "Quality failure NCR-77"}, "update_supplier_status"),
        (PROCUREMENT, "request_new_purchase_order", {"supplier_id": "SUP-002", "reason": "Monthly stock",
                                                     "lines": [{"item_code": "BLT-M8-100", "quantity": 10}]},
         "create_purchase_order"),
        (PROCUREMENT, "request_purchase_order_status", {"po_number": "PO-1006", "new_status": "closed",
                                                        "reason": "Last 20 nuts will not come"},
         "update_purchase_order_status"),
        (PROCUREMENT, "request_goods_receipt", {"po_number": "PO-1006", "reason": "Delivered today",
                                                "lines": [{"item_code": "NUT-M8-100", "quantity_received": "20"}]},
         "record_goods_receipt"),
        (ANALYST, "request_record_invoice", {"invoice": scenario_invoice("S2_price_plus_5pct"),
                                             "routing_status": "on_hold", "reason": "Price 5% above PO"},
         "record_invoice"),
        (ANALYST, "request_invoice_status", {
            "invoice_id": answer_of(system, ANALYST, "search_invoices", {"status": "on_hold"})["results"][0]["invoice_id"],
            "new_status": "exception", "reason": "Supplier disputes the quantity"}, "update_invoice_status"),
    ]
    for person, tool, arguments, request_type in asked:
        request = answer_of(system, person, tool, arguments)
        assert (request["request_type"], request["status"]) == (request_type, "pending"), tool


def test_request_tools_reach_the_rule_they_are_named_for(system):
    is_error, text = call(system, PROCUREMENT, "request_purchase_order_status",
                          {"po_number": "PO-1006", "new_status": "cancelled", "reason": "not needed"})
    assert is_error and "close it instead" in text
    on_hold = answer_of(system, ANALYST, "search_invoices", {"status": "on_hold"})["results"][0]
    is_error, text = call(system, ANALYST, "request_invoice_status",
                          {"invoice_id": on_hold["invoice_id"], "new_status": "approved", "reason": "Looks fine"})
    assert is_error and "must be one of" in text


# --------------------------------------------------------------------------- what is sent to the system

def test_over_http_the_callers_key_person_agent_and_run_are_forwarded_and_nothing_else():
    incoming = {"authorization": "Bearer callers-key", "x-acting-as": "EMP-102", "x-agent-name": "claude-code",
                "x-run-id": "run-42", "cookie": "not-forwarded"}
    assert headers_for_system(incoming) == {"Authorization": "Bearer callers-key", "X-Channel": "mcp",
                                            "X-Acting-As": "EMP-102", "X-Agent-Name": "claude-code",
                                            "X-Run-Id": "run-42"}


def test_our_agents_are_recorded_as_the_agent_channel_and_nothing_can_claim_the_page():
    assert headers_for_system({"x-channel": "agent"})["X-Channel"] == "agent"
    assert headers_for_system({"x-channel": "page"})["X-Channel"] == "mcp"


def test_over_stdio_the_key_and_person_come_from_the_settings():
    assert headers_for_system(None, "local-key", "EMP-101") == {"Authorization": "Bearer local-key",
                                                                 "X-Channel": "mcp", "X-Acting-As": "EMP-101"}


def test_over_stdio_the_settings_name_the_tool_so_a_request_says_where_it_came_from(system):
    """Claude Desktop starts the server itself (stdio) and cannot send headers: PROCURE_TO_PAY_AGENT_NAME
    names it, so its requests show 'through Claude Desktop' on the agent page."""
    assert headers_for_system(None, "k", "EMP-101", "claude-desktop")["X-Agent-Name"] == "claude-desktop"

    async def go():
        server = build_mcp_server(api_base_url="http://procure-to-pay", stdio_key=TEST_MCP_KEY,
                                  stdio_acting_as=PROCUREMENT, stdio_agent_name="claude-desktop", http_transport=system)
        async with Client(server) as client:
            result = await client.call_tool("request_purchase_order_status", {
                "po_number": "PO-1010", "new_status": "cancelled", "reason": "Asked from Claude Desktop."})
        return json.loads(result.content[0].text)

    asked = anyio.run(go)
    assert asked["agent_name"] == "claude-desktop" and asked["requested_via"] == "mcp"


def test_even_the_page_key_cannot_approve_through_the_mcp_server(system):
    """With no approve tool, a leaked page key used through MCP still cannot approve anything."""
    async def go():
        async with Client(build_mcp_server(api_base_url="http://procure-to-pay", stdio_key=TEST_PAGE_KEY,
                                           stdio_acting_as=MANAGER, http_transport=system)) as client:
            return [tool.name for tool in (await client.list_tools()).tools]

    assert not [name for name in anyio.run(go) if "approve" in name]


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


def test_over_http_the_callers_key_person_and_agent_name_reach_the_system(system):
    is_error, text = over_http(system, {"Authorization": f"Bearer {TEST_MCP_KEY}", "X-Acting-As": ANALYST,
                                        "X-Agent-Name": "claude-code", "X-Run-Id": "run-http-1"},
                               "get_supplier", {"supplier_id": "SUP-002"})
    assert not is_error and "SUP-002" in text
    from procure_to_pay.audit.audit_log import search_events

    with database_session() as session:
        event = search_events(session, acting(session, MANAGER), run_id="run-http-1")["results"][0]
    assert (event["channel"], event["agent_name"], event["actor_employee_code"]) == ("mcp", "claude-code", ANALYST)


def test_over_http_a_caller_without_a_key_is_refused_even_if_the_server_has_one(system):
    is_error, text = over_http(system, {"X-Acting-As": ANALYST}, "get_supplier", {"supplier_id": "SUP-002"},
                               environment={"PROCURE_TO_PAY_MCP_KEY": TEST_MCP_KEY,
                                            "PROCURE_TO_PAY_ACTING_AS": MANAGER})
    assert is_error and text.startswith("REFUSED: Send the MCP server's or the agent page's key")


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
        "PROCURE_TO_PAY_API_URL": "http://procure-to-pay:8000/", "PROCURE_TO_PAY_MCP_KEY": "k-x",
        "PROCURE_TO_PAY_ACTING_AS": "EMP-101", "PROCURE_TO_PAY_AGENT_NAME": "claude-desktop",
        "PROCURE_TO_PAY_MCP_PORT": "9100", "PROCURE_TO_PAY_MCP_ALLOWED_HOSTS": "mcp.acme.example"})
    assert settings.api_url == "http://procure-to-pay:8000" and settings.stdio_key == "k-x"
    assert settings.stdio_acting_as == "EMP-101" and settings.stdio_agent_name == "claude-desktop"
    assert settings.port == 9100 and "mcp.acme.example" in settings.allowed_hosts
    assert "procure-to-pay-mcp:*" in settings.allowed_hosts and "localhost:*" in settings.allowed_hosts
    default = McpServerSettings.from_environment({})
    assert (default.api_url, default.port, default.stdio_key, default.stdio_acting_as) == \
        ("http://localhost:8000", 8100, None, None)
