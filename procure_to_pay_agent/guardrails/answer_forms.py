"""answer_forms.py - the fixed forms a model must answer in. Anything that does not fit is refused, sent
back once with the reason (harness/model_calls.py), and never reaches the rest of the run.

  InvoiceReading   what Intake reads from an invoice (or from one page of it)
  join_pages       many page readings -> one invoice reading
  as_invoice       a reading -> the plain invoice the matching rules (reasoning/) work on
"""

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field, StringConstraints

GSTIN_SHAPE = r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$"


def plain_amount(value):
    """'₹ 1,234.50' or 'INR 1,234.50' -> '1234.50'. Junk stays junk, so the Decimal check refuses it."""
    if isinstance(value, str):
        cleaned = re.sub(r"(?i)^\s*(₹|rs\.?|inr)\s*", "", value).replace(",", "").strip()
        try:
            Decimal(cleaned)
        except InvalidOperation:
            return value
        return cleaned or None
    return value


def blank_is_none(value):
    return None if isinstance(value, str) and not value.strip() else value


Amount = Annotated[Decimal, BeforeValidator(plain_amount)]
Text = Annotated[str | None, BeforeValidator(blank_is_none)]
StateCode = Annotated[Annotated[str, StringConstraints(pattern=r"^\d{2}$")] | None, BeforeValidator(blank_is_none)]
Gstin = Annotated[Annotated[str, StringConstraints(pattern=GSTIN_SHAPE)] | None, BeforeValidator(blank_is_none)]


class InvoiceLine(BaseModel):
    line_number: int | None = None
    item_code: Text = None
    description: Text = None
    quantity: Amount | None = None
    unit_price: Amount | None = None
    line_total: Amount | None = None


class InvoiceReading(BaseModel):
    """Leave out what you cannot read: never guess."""
    is_invoice: bool = Field(description="false if the picture or document is not a supplier's invoice")
    supplier_name: Text = None
    supplier_gstin: Gstin = None
    invoice_number: Text = None
    invoice_date: Annotated[date | None, BeforeValidator(blank_is_none)] = None
    po_number: Text = None
    place_of_supply_state_code: StateCode = Field(default=None, description="the 2-digit state code after 'Place of supply'")
    lines: list[InvoiceLine] = Field(default_factory=list)
    subtotal: Amount | None = None
    cgst_amount: Amount | None = None
    sgst_amount: Amount | None = None
    igst_amount: Amount | None = None
    total: Amount | None = None


HEADER_FIELDS = ("supplier_name", "supplier_gstin", "invoice_number", "invoice_date", "po_number",
                 "place_of_supply_state_code")
TOTAL_FIELDS = ("subtotal", "cgst_amount", "sgst_amount", "igst_amount", "total")


def join_pages(readings: list[InvoiceReading]) -> InvoiceReading:
    """Pages of one invoice -> one reading: each header field from the first page that shows it, the lines
    of every page in order (a line repeated across a page break is kept once), the totals from the
    last page that shows them."""
    joined = {"is_invoice": any(reading.is_invoice for reading in readings), "lines": []}
    for name in HEADER_FIELDS:
        joined[name] = next((getattr(r, name) for r in readings if getattr(r, name) is not None), None)
    for name in TOTAL_FIELDS:
        joined[name] = next((getattr(r, name) for r in reversed(readings) if getattr(r, name) is not None), None)
    seen = set()
    for reading in readings:
        for line in reading.lines:
            key = line.line_number if line.line_number is not None else id(line)
            if key not in seen:
                seen.add(key)
                joined["lines"].append(line)
    return InvoiceReading(**joined)


def as_invoice(reading: InvoiceReading) -> dict:
    """The reading as plain data (amounts as exact text such as '27730.00'), in the same shape as the
    application's invoices, which is what reasoning/ and the MCP tools expect."""
    return reading.model_dump(mode="json", exclude={"is_invoice"})
