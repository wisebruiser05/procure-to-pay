"""case_history.py - an invoice's audit lines, told as a short story a person can read.

The audit log stores precise lines ("agent_step / intake / read 1 page from the PDF text", "api_call
GET /api/v1/purchase-orders/{po_number}", "request_decided ..."). On a case page they become sentences:

    Invoice file uploaded by Analyst A••• R••• (EMP-102): PDF, 1 page
    Agent read 3 lines from the PDF text
    Agent matched it to PO-1001: all 5 checks passed
    Sent for approval by Analyst A••• R••• (EMP-102) (request #41)
    Approved for payment by Manager R••• S••• (EMP-104)

Names are shown only as masked initials with the employee code, and the details were already masked
before they were stored, so a history can never show personal data. Lines that mean nothing to a
reader (model calls, raw look-ups the agent repeats) are left out; nothing is invented.
"""

import re

from procure_to_pay.audit.personal_data_masking import initials
from procure_to_pay.database.tables import AuditEvent

STATUS_WORDS = {"ready_for_approval": "Ready for approval", "on_hold": "On hold", "duplicate": "Duplicate",
                "exception": "Exception", "approved": "Approved"}
PROPOSAL_TONE = {"ready for approval": "done", "on hold": "warn", "duplicate": "bad", "exception": "bad"}
CLIENT_NAMES = {"claude-code": "Claude Code", "vscode": "VS Code", "claude-desktop": "Claude Desktop"}
LOOK_UPS = {
    "GET /api/v1/purchase-orders/{po_number}": "Agent looked up {target}",
    "GET /api/v1/purchase-orders/{po_number}/goods-receipts": "Agent looked up the goods receipts for {target}",
    "GET /api/v1/suppliers/{supplier_id}": "Agent checked the supplier record {target}",
    "GET /api/v1/suppliers/{supplier_id}/contract-prices/{item_code}": "Agent read the contract price ({target})",
    "POST /api/v1/invoices/find-duplicates": "Agent searched for duplicates",
}


def client_name(agent_name: str | None) -> str:
    """The tool a request came through over MCP: 'VS Code', 'Claude Code', or its own name."""
    return CLIENT_NAMES.get(agent_name or "", agent_name or "an MCP client")


def masked_person(role: str | None, full_name: str | None, employee_code: str | None) -> str:
    """'Analyst A••• R••• (EMP-102)': the role, masked initials and the employee code."""
    if not employee_code:
        return "the system"
    name = initials(full_name).replace("*", "•") if full_name else ""
    return " ".join(part for part in (role, name, f"({employee_code})") if part)


def sentence(event: AuditEvent, names: dict[str, str]) -> dict | None:
    """One audit line as {at, text, detail, who, tone}; None for lines a reader does not need."""
    who = masked_person(event.actor_role, names.get(event.actor_employee_code or ""), event.actor_employee_code)
    details = event.details or {}
    step, agent = event.action, event.agent_name

    def say(text: str, tone: str = "info", detail: str | None = None) -> dict:
        return {"at": event.occurred_at, "text": text, "detail": detail, "who": None, "tone": tone,
                "event_type": event.event_type}

    if event.event_type == "agent_step":
        if step == "model call" or step.startswith("in scope") or step.startswith("answered"):
            return None
        if step.startswith("file accepted:"):
            kind, _, pages = step.removeprefix("file accepted: ").partition(", ")
            return say(f"Invoice file uploaded by {who}: {kind.upper()}, {pages}")
        if step == "file refused":
            return say("The file was refused before any AI saw it", "bad", details.get("reason"))
        if step.startswith("read "):
            lines = details.get("lines")
            how = "from the PDF text" if "PDF text" in step else "with the vision model"
            return say(f"Agent read {lines} line{'s' * (lines != 1)} {how}" if lines is not None else f"Agent {step}")
        if step == "maths proof passed":
            return say("Totals add up (worked out in code, not by the AI)", "done")
        if step.startswith("maths proof failed"):
            again = "reading once more" in step
            issues = details.get("issues") or details.get("problems")
            issue = issues[0] if isinstance(issues, list) and issues else issues if isinstance(issues, str) else None
            return say("Totals did not add up, so the agent read the invoice once more" if again
                       else "Totals do not add up", "warn" if again else "bad", issue)
        if step == "possible prompt injection":
            return say("Hidden instructions found in the file: ignored, and the invoice flagged for a person", "bad")
        if step == "not an invoice":
            return say("The file is not an invoice", "bad")
        if match := re.match(r"(\d+) checks, (\d+) failed", step):
            total, failed = int(match.group(1)), int(match.group(2))
            po_number = details.get("po_number") or "the purchase order"
            if failed == 0:
                return say(f"Agent matched it to {po_number}: all {total} checks passed", "done")
            names_failed = ", ".join(details.get("failed") or [])
            return say(f"Agent matched it to {po_number}: {failed} of {total} checks failed", "warn", names_failed or None)
        if step.startswith("no purchase order"):
            return say(f"No purchase order {step.removeprefix('no purchase order ')} could be found", "bad")
        if step.startswith("explained"):
            return say("Agent explained the problem, citing the AP policy")
        if step.startswith("citation check"):
            return say("Agent re-checked its policy citations", "info")
        if step.startswith("proposed: "):
            status = step.removeprefix("proposed: ")
            rule = details.get("rule")
            citation = rule if not rule or "§" in rule else f"ap-policy.pdf §{rule}"
            return say(f"Agent proposed: {status.capitalize()}", PROPOSAL_TONE.get(status, "info"), citation)
        return say(f"Agent ({agent}): {step}")

    if event.event_type == "api_call":
        if event.outcome != "success":
            return say("A look-up failed", "bad", details.get("problem")) if event.run_id else None
        text = LOOK_UPS.get(step)
        return say(text.format(target=event.target_reference)) if text else None

    if event.event_type == "change_requested":
        request_id, summary, reason = details.get("request_id"), details.get("summary") or "", details.get("reason")
        via = f" through {client_name(agent)}" if event.channel == "mcp" else ""
        if step == "request record_invoice":
            return {**say(f"Sent for approval by {who}{via} (request #{request_id})", "info", reason), "who": who}
        if step == "request update_invoice_status":
            change = summary.split(": ", 1)[-1]
            return {**say(f"Status change asked by {who}{via}: {change}", "info", reason), "who": who}
        if step == "request record_goods_receipt":
            return {**say(f"Goods receipt asked by {who}{via}", "info", summary), "who": who}
        return {**say(f"Asked by {who}{via}: {summary}", "info", reason), "who": who}

    if event.event_type == "request_decided":
        request_id = details.get("request_id")
        if step == "reject request":
            return {**say(f"Rejected by {who} (request #{request_id})", "bad", details.get("note")), "who": who}
        result = details.get("result") or ""
        if "APPROVED for payment" in result:
            return None  # the 'Approved for payment' line that follows says it better
        if details.get("request_type") == "record_goods_receipt":
            return {**say(f"Goods receipt approved by {who}", "done", result), "who": who}
        if details.get("request_type") == "record_invoice":
            status = re.search(r"status ([A-Z ]+)\.", result)
            recorded = status.group(1).strip().capitalize() if status else "recorded"
            return {**say(f"Recorded as {recorded} by {who} (request #{request_id})", "info"), "who": who}
        return {**say(f"Approved by {who} (request #{request_id})", "done", result), "who": who}

    if event.event_type == "invoice_approved":
        return {**say(f"Approved for payment by {who}", "done"), "who": who}

    if event.event_type in ("refusal", "rule_failed"):
        return {**say(f"Refused: {step}", "bad", details.get("reason")), "who": who}
    return None


def tell(events: list[AuditEvent], names: dict[str, str]) -> list[dict]:
    """The readable story of these audit lines, oldest first, without repeating the same look-up."""
    story, seen = [], set()
    for event in sorted(events, key=lambda line: (line.occurred_at, line.id)):
        line = sentence(event, names)
        if line is None:
            continue
        repeat = (line["text"], event.run_id) if event.event_type == "api_call" else None
        if repeat and repeat in seen:
            continue
        seen.add(repeat)
        story.append(line)
    return story
