"""request_handling.py - small shared pieces for preparing and applying change requests.

Every kind of change (new supplier, supplier status, new PO, PO status, goods receipt, invoice...) has two steps,
written next to its records in suppliers.py, purchase_orders.py, goods_receipts.py and invoices.py:

  prepare_...  when someone ASKS: check the request makes sense and is allowed by policy, and
               describe it (a one-line summary, what it changes, what it replaces). Nothing changes yet.
  apply_...    when a second person APPROVES: check again (things may have changed while it waited),
               then make the change and say what was done.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import ChangeRequest, ChangeRequestStatus
from procure_to_pay.services.errors import BusinessRuleError
from procure_to_pay.settings import get_settings


@dataclass
class PreparedRequest:
    summary: str  # one line for the approvals queue, e.g. "New PO-1012 for Ironclad, INR 1,55,200.00 before GST"
    target_reference: str  # what it is about, e.g. SUP-004 or PO-1012
    proposed_values: dict  # the full change, stored as JSON
    previous_values: dict = field(default_factory=dict)  # what it replaces, for a before/after view
    policy_citations: list[str] = field(default_factory=list)


def as_json(value):
    """Exact decimals and dates become text, so the change can be stored as JSON without losing a paisa."""
    return json.loads(json.dumps(value, default=lambda item: str(item) if isinstance(item, (Decimal, date, datetime))
                                 else repr(item)))


def required_text(values: dict, field_name: str, label: str | None = None) -> str:
    text = str(values.get(field_name) or "").strip()
    if not text:
        raise BusinessRuleError(f"Please give the {label or field_name.replace('_', ' ')}.")
    return text


def pending_requests(session: Session, request_type: str) -> list[ChangeRequest]:
    return list(session.scalars(select(ChangeRequest).where(ChangeRequest.request_type == request_type,
                                                            ChangeRequest.status == ChangeRequestStatus.PENDING)))


def next_reference(prefix: str, taken: list[str], width: int, start: int = 1) -> str:
    """The next free number in a series: next_reference('PO-', ['PO-1010', 'PO-1011'], 4) -> 'PO-1012'."""
    numbers = [int(match.group(1)) for reference in taken
               if (match := re.fullmatch(re.escape(prefix) + r"(\d+)", reference or ""))]
    return f"{prefix}{max(numbers, default=start - 1) + 1:0{width}d}"


def page(limit: int | None, offset: int | None) -> tuple[int, int]:
    """A safe page of results: at most the configured maximum (50), never negative."""
    maximum = get_settings().maximum_page_size
    limit = maximum if limit is None else max(1, min(int(limit), maximum))
    return limit, max(0, int(offset or 0))


def paged_results(session, query, describe, limit: int | None, offset: int | None) -> dict:
    """One safe page of an ordered query: how many there are in all, and this page's rows described."""
    limit, offset = page(limit, offset)
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    return {"total": total, "limit": limit, "offset": offset,
            "results": [describe(row) for row in session.scalars(query.limit(limit).offset(offset))]}


def money_text(value: Decimal | None) -> str | None:
    return None if value is None else f"{Decimal(value).quantize(Decimal('0.01'))}"


def quantity_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    value = Decimal(value)
    return f"{value.normalize():f}" if value != value.to_integral() else str(int(value))
