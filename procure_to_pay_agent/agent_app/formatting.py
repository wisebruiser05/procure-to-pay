"""formatting.py - how numbers, dates and statuses look on the agent page.

Amounts the Indian way (₹5,40,891.94), dates as "16 Nov 2026", times in India time ("16 Nov 2026, 14:26"),
and each status with a plain label and a colour ("On hold" in amber, "Duplicate" in red).
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

INDIA_TIME = timezone(timedelta(hours=5, minutes=30), "IST")  # India has no daylight saving: a fixed offset
STATUS_LABELS = {"ready_for_approval": "Ready for approval", "on_hold": "On hold", "duplicate": "Duplicate",
                 "exception": "Exception", "approved": "Approved", "waiting": "Awaiting approval",
                 "pending": "Awaiting approval", "rejected": "Rejected", "applied": "Done",
                 "open": "Open", "closed": "Closed", "cancelled": "Cancelled", "active": "Active",
                 "blocked": "Blocked"}
STATUS_TONES = {"ready_for_approval": "good", "approved": "good", "applied": "good", "active": "good", "open": "info",
                "closed": "plain", "on_hold": "warn", "waiting": "info", "pending": "info", "duplicate": "bad",
                "exception": "bad", "rejected": "bad", "cancelled": "plain", "blocked": "bad"}
REQUEST_KINDS = {"record_invoice": "Record an invoice", "update_invoice_status": "Change an invoice's status",
                 "record_goods_receipt": "Record a goods receipt", "create_purchase_order": "New purchase order",
                 "cancel_purchase_order": "Cancel a purchase order", "create_supplier": "New supplier",
                 "update_supplier": "Change a supplier", "block_supplier": "Block a supplier"}


def rupees(amount) -> str:
    """₹5,40,891.94: Indian grouping (the last three digits, then pairs), always two decimals."""
    if amount is None or amount == "":
        return ""
    try:
        value = Decimal(str(amount))
    except InvalidOperation:
        return str(amount)
    sign, whole_and_paise = ("-" if value < 0 else ""), f"{abs(value):.2f}"
    whole, paise = whole_and_paise.split(".")
    head, last_three = whole[:-3], whole[-3:]
    pairs = [head[max(0, end - 2):end] for end in range(len(head), 0, -2)][::-1]
    return sign + "₹" + ",".join([*pairs, last_three]) + "." + paise


def short_rupees(amount) -> str:
    """₹12.4 lakh / ₹1.2 crore / ₹54,300: for figures and bars where space is short."""
    if amount in (None, ""):
        return ""
    value = Decimal(str(amount))
    if value >= 10_000_000:
        return f"₹{value / 10_000_000:.2f} crore"
    if value >= 100_000:
        return f"₹{value / 100_000:.1f} lakh"
    return rupees(value).rsplit(".", 1)[0]


def _as_datetime(value) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    else:
        try:
            moment = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    return moment.astimezone(INDIA_TIME) if moment.tzinfo else moment


def day(value) -> str:
    """16 Nov 2026."""
    moment = _as_datetime(value)
    return f"{moment.day} {moment:%b %Y}" if moment else ""


def when(value) -> str:
    """16 Nov 2026, 14:26 (India time)."""
    moment = _as_datetime(value)
    return f"{moment.day} {moment:%b %Y, %H:%M}" if moment else ""


def status_label(status) -> str:
    return STATUS_LABELS.get(status or "", str(status or "").replace("_", " ").capitalize())


def status_tone(status) -> str:
    return STATUS_TONES.get(status or "", "plain")


def client_name(agent_name) -> str:
    """The tool a request came through over MCP, as people call it."""
    return {"claude-code": "Claude Code", "vscode": "VS Code", "claude-desktop": "Claude Desktop"}.get(
        agent_name or "", agent_name or "an MCP client")


def initials(full_name: str | None) -> str:
    """RS for Ravi Shah: the round badge in the sidebar."""
    return "".join(part[0] for part in (full_name or "").split()[:2]).upper()


def install(environment) -> None:
    """Make these available in every template."""
    environment.filters.update(rupees=rupees, short_rupees=short_rupees, day=day, when=when,
                               status_label=status_label, status_tone=status_tone, initials=initials,
                               client_name=client_name)
    environment.globals.update(request_kinds=REQUEST_KINDS)
