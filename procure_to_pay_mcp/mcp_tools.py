"""mcp_tools.py - the tools an MCP client (Claude Code, VS Code, Claude Desktop, our AP agents) sees.

Every tool is one call to the Procure-to-Pay REST API, made with the CALLER's own API key:
  - over HTTP, the key in the client's own "Authorization: Bearer p2p_..." header;
  - over stdio (a local process), the key in PROCURE_TO_PAY_API_KEY.

The MCP server decides nothing itself: the system checks every call against the caller's role and
writes it to the audit log. Answers come back as JSON text; anything that is not a success starts
with "REFUSED: " (the role or an approval rule said no) or "ERROR: " (a business rule, a missing
record, or the system cannot be reached), followed by the system's own explanation.

There are no approve tools: only a person signed in on the Procure-to-Pay screens can approve.
"""

import json
from typing import Any
from urllib.parse import quote

import httpx
from mcp.server.mcpserver import Context, MCPServer
from mcp_types import CallToolResult, TextContent

INSTRUCTIONS = """Procure-to-Pay: the buyer company's system of record for suppliers, purchase orders,
goods receipts and supplier invoices (synthetic demo data, Indian GST, amounts in INR as exact text).
You act with the role of the person whose API key you use (call who_am_i first). You can look things up
and ASK for changes; every change waits for a person to approve it on the Procure-to-Pay screens, so
tell the user that. Cite policy rules as returned, e.g. "ap-policy.pdf §AP-4.1". Results that start
with REFUSED: or ERROR: explain why in plain words: pass that explanation on, do not retry blindly."""
FORWARDED = {"x-agent-name": "X-Agent-Name", "x-run-id": "X-Run-Id"}


def answer(text: str, is_error: bool = False) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=is_error)


def headers_for_system(incoming, stdio_api_key: str | None) -> dict[str, str]:
    """What to send to the system: the caller's own key (HTTP) or the local key (stdio), and who is calling."""
    received = {name.lower(): value for name, value in (incoming or {}).items()}
    key = received.get("authorization") or (f"Bearer {stdio_api_key}" if stdio_api_key else "")
    sent = {"Authorization": key, "X-Channel": "mcp"}
    sent.update({proper: received[name] for name, proper in FORWARDED.items() if received.get(name)})
    return sent


def segment(value) -> str:
    """A value placed inside the address, encoded so it can never point at another endpoint."""
    return quote(str(value).strip(), safe="")


def without_empty(values: dict) -> dict:
    return {key: value for key, value in values.items() if value is not None}


def build_mcp_server(api_base_url: str, stdio_api_key: str | None = None,
                     http_transport: httpx.AsyncBaseTransport | None = None) -> MCPServer:
    server = MCPServer(name="procure-to-pay", title="Procure-to-Pay", instructions=INSTRUCTIONS)

    async def api(ctx: Context, method: str, path: str, params: dict | None = None, body: Any = None) -> CallToolResult:
        try:
            async with httpx.AsyncClient(base_url=api_base_url, transport=http_transport, timeout=10) as client:
                response = await client.request(method, f"/api/v1{path}", params=without_empty(params or {}),
                                                json=body, headers=headers_for_system(ctx.headers, stdio_api_key))
        except httpx.HTTPError as problem:
            return answer(f"ERROR: The Procure-to-Pay system could not be reached ({type(problem).__name__}). "
                          "Try again in a minute; if it keeps failing, tell the Admin.", is_error=True)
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

    # ------------------------------------------------------------------------------- who am I

    @server.tool()
    async def who_am_i(ctx: Context) -> CallToolResult:
        """Whose API key this is: their name, role, what they may look up, which changes they may ask
        for, and that approvals are never possible through this connection. Call this first."""
        return await api(ctx, "GET", "/me")

    # ------------------------------------------------------------------------------- suppliers

    @server.tool()
    async def search_suppliers(ctx: Context, text: str | None = None, status: str | None = None,
                               limit: int | None = None, offset: int | None = None) -> CallToolResult:
        """Search the supplier master by part of the name, supplier id (SUP-002) or GSTIN.
        status: active or blocked. Results come in pages of at most 50 (use offset for the next page)."""
        return await api(ctx, "GET", "/suppliers", {"text": text, "status": status, "limit": limit, "offset": offset})

    @server.tool()
    async def get_supplier(ctx: Context, supplier_id: str) -> CallToolResult:
        """One supplier: GSTIN, PAN, state, payment terms, status, contact, bank details (with when they
        last changed), and the contract items with their agreed unit prices."""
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
                              due_within_days: int | None = None, overdue: bool | None = None,
                              limit: int | None = None, offset: int | None = None) -> CallToolResult:
        """Search recorded invoices. status: ready_for_approval, on_hold, exception, duplicate, approved,
        rejected or paid (several separated by commas). due_within_days / overdue: unpaid invoices only."""
        return await api(ctx, "GET", "/invoices", {"text": text, "supplier_id": supplier_id, "status": status,
                                                   "po_number": po_number, "due_within_days": due_within_days,
                                                   "overdue": overdue, "limit": limit, "offset": offset})

    @server.tool()
    async def get_invoice(ctx: Context, invoice_id: int) -> CallToolResult:
        """One recorded invoice: lines, GST amounts, status with its reason and policy citations, the six
        check results, and the Manager approval progress (e.g. approval 1 of 2)."""
        return await api(ctx, "GET", f"/invoices/{segment(invoice_id)}")

    @server.tool()
    async def find_duplicate_invoices(ctx: Context, invoice: dict[str, Any]) -> CallToolResult:
        """Recorded invoices AND waiting requests that look like this invoice (same supplier and number,
        or same amount, date and PO). Records nothing. invoice: supplier_id, invoice_number, invoice_date,
        po_number, total_amount and lines, as for request_record_invoice."""
        return await api(ctx, "POST", "/invoices/find-duplicates", body=invoice)

    @server.tool()
    async def check_invoice(ctx: Context, invoice: dict[str, Any]) -> CallToolResult:
        """Run every system check on an invoice without recording it: three-way match (price within 2%),
        quantities against goods received, arithmetic, GST (GSTIN, CGST+SGST vs IGST, rates), duplicates
        and supplier status. Returns each check with citations and the status the policy demands."""
        return await api(ctx, "POST", "/invoices/check", body=invoice)

    # ------------------------------------------------------------------------------- the approvals queue

    @server.tool()
    async def list_requests(ctx: Context, status: str | None = None, request_type: str | None = None,
                            waiting_for_me: bool | None = None, requested_by_me: bool | None = None,
                            limit: int | None = None, offset: int | None = None) -> CallToolResult:
        """Change requests and their decisions. status: pending, applied or rejected. waiting_for_me: pending
        requests the key's owner could decide on the screens; requested_by_me: what they asked for."""
        return await api(ctx, "GET", "/requests", {"status": status, "request_type": request_type,
                                                   "waiting_for_me": waiting_for_me, "requested_by_me": requested_by_me,
                                                   "limit": limit, "offset": offset})

    @server.tool()
    async def get_request(ctx: Context, request_id: int) -> CallToolResult:
        """One change request: what was asked, by whom and through which channel, and its decision."""
        return await api(ctx, "GET", f"/requests/{segment(request_id)}")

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
    async def request_record_invoice(ctx: Context, invoice: dict[str, Any], routing_status: str, reason: str,
                                     policy_citations: list[str] | None = None, file_name: str | None = None,
                                     page_count: int | None = None) -> CallToolResult:
        """ASK to record a supplier invoice (Analyst role). It waits for a person's approval on the screens.
        invoice: supplier_id, invoice_number, invoice_date (YYYY-MM-DD), po_number, supplier_gstin,
        place_of_supply_state_code, subtotal, cgst_amount, sgst_amount, igst_amount, total_amount, and lines
        [{line_number, item_code, description, quantity, unit_price, line_total}], amounts as text.
        routing_status: ready_for_approval, on_hold, exception or duplicate. The system re-runs every check
        and refuses ready_for_approval for a duplicate, a GST failure or a blocked supplier."""
        return await ask(ctx, "record_invoice", {"invoice": invoice, "routing_status": routing_status,
                                                 "file_name": file_name, "page_count": page_count},
                         reason, policy_citations)

    @server.tool()
    async def request_invoice_status_update(ctx: Context, invoice_id: int, new_status: str, reason: str,
                                            policy_citations: list[str] | None = None) -> CallToolResult:
        """ASK to move a recorded invoice between ready_for_approval, on_hold, exception and duplicate
        (Analyst role), e.g. once the missing goods arrived. Never to approved: only a Manager on the
        screens approves payment. The reason is required."""
        return await ask(ctx, "update_invoice_status", {"invoice_id": invoice_id, "new_status": new_status},
                         reason, policy_citations)

    @server.tool()
    async def request_new_supplier(ctx: Context, supplier: dict[str, Any], reason: str) -> CallToolResult:
        """ASK to add a supplier (Procurement role). supplier: name, gstin, pan, address, contact_name,
        contact_phone, contact_email, bank_name, bank_account_number, bank_ifsc, payment_terms_days.
        The GSTIN check digit and PAN are verified; a Manager approves."""
        return await ask(ctx, "create_supplier", {"supplier": supplier}, reason)

    @server.tool()
    async def request_supplier_update(ctx: Context, supplier_id: str, changes: dict[str, Any],
                                      reason: str) -> CallToolResult:
        """ASK to change supplier details or status (Procurement role). changes may hold name, address,
        contact_name, contact_phone, contact_email, payment_terms_days, status (active/blocked),
        status_reason. Bank details need request_bank_change instead."""
        return await ask(ctx, "update_supplier", {"supplier_id": supplier_id, "changes": changes}, reason)

    @server.tool()
    async def request_bank_change(ctx: Context, supplier_id: str, bank_name: str, bank_account_number: str,
                                  bank_ifsc: str, verification: dict[str, Any], reason: str) -> CallToolResult:
        """ASK to change a supplier's bank account (Procurement role). A person must first call the supplier
        back on the phone number ALREADY in the master data. verification: called_by, phone_number (the
        number on file), called_at (ISO date-time, not in the future), notes. A Manager approves."""
        return await ask(ctx, "change_supplier_bank_account", {
            "supplier_id": supplier_id, "bank_name": bank_name, "bank_account_number": bank_account_number,
            "bank_ifsc": bank_ifsc, "verification": verification}, reason)

    @server.tool()
    async def request_new_purchase_order(ctx: Context, supplier_id: str, lines: list[dict[str, Any]], reason: str,
                                         expected_delivery_date: str | None = None,
                                         delivery_location: str | None = None,
                                         notes: str | None = None) -> CallToolResult:
        """ASK to place a purchase order (Procurement role) with an active supplier, at the contract's agreed
        prices only. lines: [{item_code, quantity}] (unit_price is taken from the contract). A Manager approves."""
        return await ask(ctx, "create_purchase_order", {
            "supplier_id": supplier_id, "lines": lines, "expected_delivery_date": expected_delivery_date,
            "delivery_location": delivery_location, "notes": notes}, reason)

    @server.tool()
    async def request_cancel_purchase_order(ctx: Context, po_number: str, reason: str) -> CallToolResult:
        """ASK to cancel an open purchase order on which nothing has been received yet (Procurement role)."""
        return await ask(ctx, "cancel_purchase_order", {"po_number": po_number, "reason": reason}, reason)

    @server.tool()
    async def request_close_purchase_order(ctx: Context, po_number: str, reason: str) -> CallToolResult:
        """ASK to close a part-delivered purchase order whose remaining goods will not come (Procurement role)."""
        return await ask(ctx, "close_purchase_order", {"po_number": po_number, "reason": reason}, reason)

    @server.tool()
    async def request_goods_receipt(ctx: Context, po_number: str, lines: list[dict[str, Any]], reason: str,
                                    received_date: str | None = None, notes: str | None = None) -> CallToolResult:
        """ASK to record goods received against an open purchase order (Procurement role).
        lines: [{item_code, quantity_received}]. Never more in total than was ordered."""
        return await ask(ctx, "record_goods_receipt", {"po_number": po_number, "lines": lines,
                                                       "received_date": received_date, "notes": notes},
                         reason)

    return server
