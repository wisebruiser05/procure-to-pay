"""mcp_tools.py - the 19 tools an MCP client (Claude Code, VS Code, Claude Desktop, our AP agents) sees.

Every tool is one call to the Procure-to-Pay REST API, made with the MCP server's key and for the
person the caller acts as:
  - over HTTP, the caller sends "Authorization: Bearer <PROCURE_TO_PAY_MCP_KEY>" and
    "X-Acting-As: EMP-102"; both are passed on unchanged;
  - over stdio (a local process), both come from PROCURE_TO_PAY_MCP_KEY and PROCURE_TO_PAY_ACTING_AS.

The MCP server decides nothing itself: the system checks every call against that person's role
and writes it to the audit log. Answers come back as JSON text; anything that is not a success
starts with "REFUSED: " (the role or an approval rule said no) or "ERROR: " (a business rule, a
missing record, or the system cannot be reached), followed by the system's own explanation.

  12 look-ups  suppliers, purchase orders, goods receipts, invoices, duplicates, the approvals
               queue, the AP policy and the contracts
   7 requests  new supplier, supplier status, new purchase order, purchase order status, goods
               receipt, record invoice, invoice status - each waits for a Manager's approval

There is no approve tool, and the MCP key could not approve anyway: only a Manager on the agent
page approves (ap-policy.pdf §AP-2.3).
"""

import json
from typing import Any
from urllib.parse import quote

import httpx
from mcp.server.mcpserver import Context, MCPServer
from mcp_types import CallToolResult, TextContent

INSTRUCTIONS = """Procure-to-Pay: the buyer company's system of record for suppliers, purchase orders,
goods receipts and supplier invoices (synthetic demo data, Indian GST, amounts in INR as exact text).
You act for one person, with their role: Procurement (EMP-101) asks for supplier, purchase order and
goods receipt changes; an Analyst (EMP-102, EMP-103) asks for invoice changes; the Manager (EMP-104)
only approves, on the agent page. You can look things up and ASK for changes; every change waits for
the Manager's approval on the agent page, so tell the user that. Cite policy rules as returned, e.g.
"ap-policy.pdf §AP-4.1". Results that start with REFUSED: or ERROR: explain why in plain words: pass
that explanation on, do not retry blindly."""
FORWARDED = {"x-acting-as": "X-Acting-As", "x-agent-name": "X-Agent-Name", "x-run-id": "X-Run-Id"}


def answer(text: str, is_error: bool = False) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=is_error)


def headers_for_system(incoming, stdio_key: str | None = None, stdio_acting_as: str | None = None,
                       stdio_agent_name: str | None = None) -> dict[str, str]:
    """What to send to the system: the key, the person and the tool's name from the caller (HTTP) or
    from the settings (stdio), and which program is calling. The channel is mcp, or agent for our own agents."""
    received = {name.lower(): value for name, value in (incoming or {}).items()}
    key = received.get("authorization") or (f"Bearer {stdio_key}" if stdio_key else "")
    channel = "agent" if received.get("x-channel", "").strip().lower() == "agent" else "mcp"
    sent = {"Authorization": key, "X-Channel": channel}
    if stdio_acting_as:
        sent["X-Acting-As"] = stdio_acting_as
    if stdio_agent_name:
        sent["X-Agent-Name"] = stdio_agent_name
    sent.update({proper: received[name] for name, proper in FORWARDED.items() if received.get(name)})
    return sent


def segment(value) -> str:
    """A value placed inside the address, encoded so it can never point at another endpoint."""
    return quote(str(value).strip(), safe="")


def without_empty(values: dict) -> dict:
    return {key: value for key, value in values.items() if value is not None}


def build_mcp_server(api_base_url: str, stdio_key: str | None = None, stdio_acting_as: str | None = None,
                     stdio_agent_name: str | None = None, http_transport: httpx.AsyncBaseTransport | None = None) -> MCPServer:
    server = MCPServer(name="procure-to-pay", title="Procure-to-Pay", instructions=INSTRUCTIONS)

    async def api(ctx: Context, method: str, path: str, params: dict | None = None, body: Any = None) -> CallToolResult:
        try:
            async with httpx.AsyncClient(base_url=api_base_url, transport=http_transport, timeout=10) as client:
                response = await client.request(method, f"/api/v1{path}", params=without_empty(params or {}),
                                                json=body, headers=headers_for_system(ctx.headers, stdio_key, stdio_acting_as,
                                                                           stdio_agent_name))
        except httpx.HTTPError as problem:
            return answer(f"ERROR: The Procure-to-Pay system could not be reached ({type(problem).__name__}). "
                          "Try again in a minute; if it keeps failing, check that the system is running.", is_error=True)
        try:
            content = response.json()
        except ValueError:
            return answer(f"ERROR: The Procure-to-Pay system gave an unreadable answer (HTTP {response.status_code}).",
                          is_error=True)
        if response.status_code in (401, 403):
            return answer(f"REFUSED: {content.get('error')}", is_error=True)
        if response.status_code >= 400:
            return answer(f"ERROR: {content.get('error')}", is_error=True)
        return answer(json.dumps(content, indent=2, ensure_ascii=False))

    async def ask(ctx: Context, request_type: str, values: dict, reason: str,
                  policy_citations: list[str] | None = None) -> CallToolResult:
        return await api(ctx, "POST", "/requests", body={"request_type": request_type, "values": without_empty(values),
                                                          "reason": reason, "policy_citations": policy_citations or []})

    # ------------------------------------------------------------------------------- suppliers

    @server.tool()
    async def search_suppliers(ctx: Context, text: str | None = None, status: str | None = None,
                               limit: int | None = None, offset: int | None = None) -> CallToolResult:
        """Search the supplier master by part of the name, supplier id (SUP-002) or GSTIN.
        status: active or blocked. Results come in pages of at most 50 (use offset for the next page)."""
        return await api(ctx, "GET", "/suppliers", {"text": text, "status": status, "limit": limit, "offset": offset})

    @server.tool()
    async def get_supplier(ctx: Context, supplier_id: str) -> CallToolResult:
        """One supplier: GSTIN, PAN, state, payment terms, status (active or blocked, with the reason),
        contact, bank details, and the contract items with their agreed unit prices."""
        return await api(ctx, "GET", f"/suppliers/{segment(supplier_id)}")

    # ------------------------------------------------------------------------------- purchasing

    @server.tool()
    async def search_purchase_orders(ctx: Context, text: str | None = None, supplier_id: str | None = None,
                                     status: str | None = None, limit: int | None = None,
                                     offset: int | None = None) -> CallToolResult:
        """Search purchase orders by PO number or supplier name; status: open, closed or cancelled."""
        return await api(ctx, "GET", "/purchase-orders", {"text": text, "supplier_id": supplier_id, "status": status,
                                                          "limit": limit, "offset": offset})

    @server.tool()
    async def get_purchase_order(ctx: Context, po_number: str) -> CallToolResult:
        """One purchase order (e.g. PO-1006) with each line's ordered quantity, agreed unit price, GST rate,
        and how much has been received and invoiced so far."""
        return await api(ctx, "GET", f"/purchase-orders/{segment(po_number)}")

    @server.tool()
    async def get_goods_receipts(ctx: Context, po_number: str) -> CallToolResult:
        """Every goods receipt (GRN) recorded against one purchase order, plus the total received per
        item: what a three-way match compares the invoice quantities against."""
        return await api(ctx, "GET", f"/purchase-orders/{segment(po_number)}/goods-receipts")

    # ------------------------------------------------------------------------------- invoices

    @server.tool()
    async def search_invoices(ctx: Context, text: str | None = None, supplier_id: str | None = None,
                              status: str | None = None, po_number: str | None = None,
                              limit: int | None = None, offset: int | None = None) -> CallToolResult:
        """Search recorded invoices by part of the invoice number, supplier name or PO number.
        status: ready_for_approval, on_hold, exception, duplicate or approved (several separated by commas)."""
        return await api(ctx, "GET", "/invoices", {"text": text, "supplier_id": supplier_id, "status": status,
                                                   "po_number": po_number, "limit": limit, "offset": offset})

    @server.tool()
    async def get_invoice(ctx: Context, invoice_id: int) -> CallToolResult:
        """One recorded invoice: lines, GST amounts, status with its reason and policy citations, the
        checks the agent made, and how it was recorded (channel, agent run, request)."""
        return await api(ctx, "GET", f"/invoices/{segment(invoice_id)}")

    @server.tool()
    async def find_duplicate_invoices(ctx: Context, invoice: dict[str, Any]) -> CallToolResult:
        """Recorded invoices AND waiting requests that look like this invoice (same supplier and number,
        or same amount, date and PO). Records nothing. invoice: supplier_id, invoice_number, invoice_date,
        po_number, total_amount and lines, as for request_record_invoice."""
        return await api(ctx, "POST", "/invoices/find-duplicates", body=invoice)

    # ------------------------------------------------------------------------------- the approvals queue

    @server.tool()
    async def list_requests(ctx: Context, status: str | None = None, request_type: str | None = None,
                            waiting_for_me: bool | None = None, requested_by_me: bool | None = None,
                            limit: int | None = None, offset: int | None = None) -> CallToolResult:
        """Change requests and their decisions. status: pending, applied or rejected. waiting_for_me: pending
        requests the person could decide (the Manager, on the agent page); requested_by_me: what they asked for."""
        return await api(ctx, "GET", "/requests", {"status": status, "request_type": request_type,
                                                   "waiting_for_me": waiting_for_me, "requested_by_me": requested_by_me,
                                                   "limit": limit, "offset": offset})

    # ------------------------------------------------------------------------------- company documents

    @server.tool()
    async def search_documents(ctx: Context, question: str, file_name: str | None = None,
                               limit: int | None = None) -> CallToolResult:
        """Find the policy rules or contract clauses that answer a question, each with its citation
        (e.g. "ap-policy.pdf §AP-4.1"). file_name limits the search to one document, e.g. contract-voltway.pdf.
        Weak matches are left out: an empty result means the documents do not cover it."""
        return await api(ctx, "GET", "/documents/search", {"question": question, "file_name": file_name,
                                                           "limit": limit})

    @server.tool()
    async def get_document_section(ctx: Context, file_name: str, section_id: str) -> CallToolResult:
        """The exact text of one section, for quoting: e.g. file_name ap-policy.pdf, section_id AP-4.1;
        or contract-ironclad.pdf, 3.1."""
        return await api(ctx, "GET", f"/documents/{segment(file_name)}/sections/{segment(section_id)}")

    @server.tool()
    async def get_contract_price(ctx: Context, supplier_id: str, item_code: str) -> CallToolResult:
        """The agreed unit price, unit, HSN code and GST rate of an item, quoted from the supplier's signed
        contract price schedule (clause 3.1), with its citation."""
        return await api(ctx, "GET", f"/suppliers/{segment(supplier_id)}/contract-prices/{segment(item_code)}")

    # ------------------------------------------------------------------------------- asking for changes

    @server.tool()
    async def request_new_supplier(ctx: Context, supplier: dict[str, Any], reason: str) -> CallToolResult:
        """ASK to add a supplier (Procurement). supplier: name, gstin, pan, address, contact_name,
        contact_phone, contact_email, bank_name, bank_account_number, bank_ifsc, payment_terms_days.
        The PAN must be the one inside the GSTIN. The Manager approves on the agent page."""
        return await ask(ctx, "create_supplier", {"supplier": supplier}, reason)

    @server.tool()
    async def request_supplier_status(ctx: Context, supplier_id: str, new_status: str, status_reason: str,
                                      reason: str = "") -> CallToolResult:
        """ASK to block or unblock a supplier (Procurement). new_status: active or blocked; status_reason
        is required. A blocked supplier's invoices are never approved (ap-policy.pdf §AP-7.8)."""
        return await ask(ctx, "update_supplier_status", {"supplier_id": supplier_id, "new_status": new_status,
                                                         "status_reason": status_reason}, reason or status_reason)

    @server.tool()
    async def request_new_purchase_order(ctx: Context, supplier_id: str, lines: list[dict[str, Any]], reason: str,
                                         expected_delivery_date: str | None = None,
                                         delivery_location: str | None = None,
                                         notes: str | None = None) -> CallToolResult:
        """ASK to place a purchase order (Procurement) with an active supplier, at the contract's agreed
        prices only. lines: [{item_code, quantity}] (unit_price is taken from the contract)."""
        return await ask(ctx, "create_purchase_order", {
            "supplier_id": supplier_id, "lines": lines, "expected_delivery_date": expected_delivery_date,
            "delivery_location": delivery_location, "notes": notes}, reason)

    @server.tool()
    async def request_purchase_order_status(ctx: Context, po_number: str, new_status: str,
                                            reason: str) -> CallToolResult:
        """ASK to change an open purchase order's status (Procurement). new_status: cancelled (only while
        nothing has been received) or closed (part delivered; the rest will not come). Reason required."""
        return await ask(ctx, "update_purchase_order_status", {"po_number": po_number, "new_status": new_status},
                         reason)

    @server.tool()
    async def request_goods_receipt(ctx: Context, po_number: str, lines: list[dict[str, Any]], reason: str,
                                    received_date: str | None = None, notes: str | None = None) -> CallToolResult:
        """ASK to record goods received against an open purchase order (Procurement).
        lines: [{item_code, quantity_received}]. Never more in total than was ordered."""
        return await ask(ctx, "record_goods_receipt", {"po_number": po_number, "lines": lines,
                                                       "received_date": received_date, "notes": notes},
                         reason)

    @server.tool()
    async def request_record_invoice(ctx: Context, invoice: dict[str, Any], routing_status: str, reason: str,
                                     policy_citations: list[str] | None = None, file_name: str | None = None,
                                     page_count: int | None = None) -> CallToolResult:
        """ASK to record a supplier invoice (Analyst). It waits for the Manager on the agent page; if
        proposed as ready_for_approval, the Manager's approval approves it for payment.
        invoice: supplier_id, invoice_number, invoice_date (YYYY-MM-DD), po_number, supplier_gstin,
        place_of_supply_state_code, subtotal, cgst_amount, sgst_amount, igst_amount, total_amount, and lines
        [{line_number, item_code, description, quantity, unit_price, line_total}], amounts as text.
        routing_status: ready_for_approval, on_hold, exception or duplicate. The system refuses
        ready_for_approval for a duplicate or a blocked supplier."""
        return await ask(ctx, "record_invoice", {"invoice": invoice, "routing_status": routing_status,
                                                 "file_name": file_name, "page_count": page_count},
                         reason, policy_citations)

    @server.tool()
    async def request_invoice_status(ctx: Context, invoice_id: int, new_status: str, reason: str,
                                     policy_citations: list[str] | None = None) -> CallToolResult:
        """ASK to move a recorded invoice between ready_for_approval, on_hold, exception and duplicate
        (Analyst), e.g. once the missing goods arrived. The Manager's approval of a move to
        ready_for_approval approves the invoice. The reason is required (ap-policy.pdf §AP-10)."""
        return await ask(ctx, "update_invoice_status", {"invoice_id": invoice_id, "new_status": new_status},
                         reason, policy_citations)

    return server
