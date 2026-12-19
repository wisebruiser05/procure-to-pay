"""invoice_facts.py - one common shape for "an invoice", wherever it comes from.

An invoice reaches the checks in three ways: typed in on a screen, sent by a program (an agent or
an MCP client) as JSON, or already stored in the database. All three are turned into InvoiceFacts,
so every check is written once. Numbers become exact Decimals here; text that is not a number is
reported as a clear error instead of crashing.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from procure_to_pay.database.tables import Invoice
from procure_to_pay.services.errors import BusinessRuleError


def to_decimal(value, field_name: str) -> Decimal:
    """'1,234.50', 1234.5 or Decimal('1234.5') -> Decimal('1234.50'). Anything else is a clear error."""
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value).replace(",", "").replace("₹", "").strip())
    except (InvalidOperation, ValueError):
        raise BusinessRuleError(f"'{field_name}' must be a number, but it is {value!r}.") from None


def to_date(value, field_name: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise BusinessRuleError(f"'{field_name}' must be a date like 2026-12-08, but it is {value!r}.") from None


@dataclass
class InvoiceLineFacts:
    line_number: int
    item_code: str | None
    description: str
    quantity: Decimal
    unit_price: Decimal
    line_total: Decimal


@dataclass
class InvoiceFacts:
    supplier_id: str
    invoice_number: str
    invoice_date: date
    po_number: str | None
    supplier_gstin: str
    place_of_supply_state_code: str
    lines: list[InvoiceLineFacts]
    subtotal: Decimal
    cgst_amount: Decimal
    sgst_amount: Decimal
    igst_amount: Decimal
    total_amount: Decimal
    file_sha256: str | None = None
    # Which stored invoice or pending request this is, so it is never reported as a duplicate of itself.
    existing_invoice_id: int | None = None
    change_request_id: int | None = None
    extra: dict = field(default_factory=dict)

    @property
    def total_tax(self) -> Decimal:
        return self.cgst_amount + self.sgst_amount + self.igst_amount

    @classmethod
    def from_stored_invoice(cls, invoice: Invoice) -> "InvoiceFacts":
        return cls(
            supplier_id=invoice.supplier_id, invoice_number=invoice.invoice_number,
            invoice_date=invoice.invoice_date, po_number=invoice.po_number, supplier_gstin=invoice.supplier_gstin,
            place_of_supply_state_code=invoice.place_of_supply_state_code,
            lines=[InvoiceLineFacts(line.line_number, line.item_code, line.description, line.quantity,
                                    line.unit_price, line.line_total) for line in invoice.lines],
            subtotal=invoice.subtotal, cgst_amount=invoice.cgst_amount, sgst_amount=invoice.sgst_amount,
            igst_amount=invoice.igst_amount, total_amount=invoice.total_amount, file_sha256=invoice.file_sha256,
            existing_invoice_id=invoice.id,
        )

    @classmethod
    def from_values(cls, values: dict, change_request_id: int | None = None) -> "InvoiceFacts":
        """Build from a dictionary (a form, a JSON request or a stored change request).
        Accepts 'total' or 'total_amount', and 'qty'/'quantity' on lines, so agents' output fits."""
        for required in ("supplier_id", "invoice_number", "invoice_date"):
            if not str(values.get(required) or "").strip():
                raise BusinessRuleError(f"the invoice is missing '{required}'.")
        lines = []
        for position, line in enumerate(values.get("lines") or [], start=1):
            quantity = to_decimal(line.get("quantity", line.get("qty")), f"line {position} quantity")
            unit_price = to_decimal(line.get("unit_price"), f"line {position} unit price")
            line_total = line.get("line_total")
            lines.append(InvoiceLineFacts(
                line_number=int(line.get("line_number") or line.get("line_no") or position),
                item_code=(line.get("item_code") or "").strip().upper() or None,
                description=line.get("description") or "",
                quantity=quantity, unit_price=unit_price,
                line_total=to_decimal(line_total, f"line {position} total") if line_total not in (None, "")
                else (quantity * unit_price).quantize(Decimal("0.01")),
            ))
        if not lines:
            raise BusinessRuleError("the invoice has no lines.")
        zero = Decimal("0.00")
        subtotal = values.get("subtotal")
        total = values.get("total_amount", values.get("total"))
        cgst = to_decimal(values.get("cgst_amount") or 0, "CGST")
        sgst = to_decimal(values.get("sgst_amount") or 0, "SGST")
        igst = to_decimal(values.get("igst_amount") or 0, "IGST")
        if not (cgst or sgst or igst) and values.get("tax") not in (None, ""):
            igst = to_decimal(values["tax"], "tax")  # a single GST figure: treated as IGST until checked
        subtotal = to_decimal(subtotal, "subtotal") if subtotal not in (None, "") else \
            sum((line.line_total for line in lines), zero)
        return cls(
            supplier_id=str(values["supplier_id"]).strip().upper(),
            invoice_number=str(values["invoice_number"]).strip(),
            invoice_date=to_date(values["invoice_date"], "invoice date"),
            po_number=(str(values.get("po_number") or "").strip().upper() or None),
            supplier_gstin=str(values.get("supplier_gstin") or "").strip().upper(),
            place_of_supply_state_code=str(values.get("place_of_supply_state_code") or "27"),
            lines=lines, subtotal=subtotal, cgst_amount=cgst, sgst_amount=sgst, igst_amount=igst,
            total_amount=to_decimal(total, "total") if total not in (None, "") else subtotal + cgst + sgst + igst,
            file_sha256=values.get("file_sha256") or None,
            existing_invoice_id=values.get("existing_invoice_id"),
            change_request_id=change_request_id,
        )

    def to_values(self) -> dict:
        """Back to a plain dictionary of strings (for storing inside a change request as JSON)."""
        return {
            "supplier_id": self.supplier_id, "invoice_number": self.invoice_number,
            "invoice_date": self.invoice_date.isoformat(), "po_number": self.po_number,
            "supplier_gstin": self.supplier_gstin, "place_of_supply_state_code": self.place_of_supply_state_code,
            "lines": [{"line_number": line.line_number, "item_code": line.item_code, "description": line.description,
                       "quantity": str(line.quantity), "unit_price": str(line.unit_price),
                       "line_total": str(line.line_total)} for line in self.lines],
            "subtotal": str(self.subtotal), "cgst_amount": str(self.cgst_amount),
            "sgst_amount": str(self.sgst_amount), "igst_amount": str(self.igst_amount),
            "total_amount": str(self.total_amount), "file_sha256": self.file_sha256,
        }
