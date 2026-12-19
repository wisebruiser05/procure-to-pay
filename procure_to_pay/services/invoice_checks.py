"""invoice_checks.py - the system's own checks on an invoice, using the system's own records.

These produce the check cards on the invoice screen. They are the system of record's cross-check:
the AI Matching agent (sub-project B) does its own three-way match and explains it; a person
approving can compare both. The system enforces only the hard rules itself when a request is applied
(duplicates, GST, blocked supplier - see change_requests.py).

  three_way_match  AP-3.1, AP-4.1, AP-4.3  PO exists, same supplier, not cancelled, items and prices
  quantities       AP-3.2, AP-4.2          goods received, quantities exact
  arithmetic       AP-5                    line totals, subtotal, total
  gst              GST-2 to GST-4          see gst_checks.py
  duplicates       AP-6                    see duplicate_checks.py
  supplier_status  SM-6.3, AP-7.8          supplier not blocked
"""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import (
    GoodsReceipt,
    Invoice,
    InvoiceLine,
    InvoiceStatus,
    Item,
    PurchaseOrder,
    PurchaseOrderStatus,
    Supplier,
    SupplierStatus,
)
from procure_to_pay.formatting import format_inr
from procure_to_pay.services.check_result import AP_POLICY, SUPPLIER_POLICY, CheckResult, cite
from procure_to_pay.services.duplicate_checks import check_duplicates
from procure_to_pay.services.gst_checks import check_gst
from procure_to_pay.services.invoice_facts import InvoiceFacts
from procure_to_pay.services.purchase_orders import received_by_item
from procure_to_pay.settings import get_settings

PRICE_TOLERANCE_PERCENT = Decimal("2")  # AP-4.1
ROUNDING = Decimal("0.01")  # AP-5


def check_three_way_match(invoice: InvoiceFacts, purchase_order: PurchaseOrder | None) -> CheckResult:
    citations = [cite(AP_POLICY, "AP-3.1"), cite(AP_POLICY, "AP-4.1"), cite(AP_POLICY, "AP-4.3")]
    if purchase_order is None:
        reason = "the invoice quotes no purchase order" if not invoice.po_number \
            else f"there is no purchase order {invoice.po_number}"
        return CheckResult("three_way_match", "3-way match", False, "No valid PO", [reason], citations)
    problems = []
    if purchase_order.supplier_id != invoice.supplier_id:
        problems.append(f"{purchase_order.po_number} was issued to {purchase_order.supplier_id}, "
                        f"not {invoice.supplier_id} (AP-3.1)")
    if purchase_order.status == PurchaseOrderStatus.CANCELLED:
        problems.append(f"{purchase_order.po_number} was cancelled (AP-3.1)")
    po_lines = {line.item_code: line for line in purchase_order.lines}
    within_tolerance = 0
    for line in invoice.lines:
        po_line = po_lines.get(line.item_code or "")
        if po_line is None:
            problems.append(f"line {line.line_number}: item {line.item_code} is not on {purchase_order.po_number} "
                            "(AP-4.3)")
            continue
        variance = ((line.unit_price - po_line.unit_price) / po_line.unit_price * 100).quantize(ROUNDING)
        if abs(variance) > PRICE_TOLERANCE_PERCENT:
            problems.append(f"line {line.line_number} ({line.item_code}): unit price {line.unit_price} is "
                            f"{variance:+}% vs {purchase_order.po_number} line {po_line.line_number} price "
                            f"{po_line.unit_price}; the limit is ±{PRICE_TOLERANCE_PERCENT}% (AP-4.1)")
        else:
            within_tolerance += 1
    count = len(invoice.lines)
    if problems:
        return CheckResult("three_way_match", "3-way match", False, f"{within_tolerance} of {count} lines within ±2%",
                           problems, citations)
    return CheckResult("three_way_match", "3-way match", True, f"{count} of {count} lines within ±2%", [], citations)


def _already_invoiced(session: Session, invoice: InvoiceFacts) -> dict[str, Decimal]:
    """Quantities already invoiced on the same PO by other invoices that count (not duplicates or rejected)."""
    rows = session.execute(
        select(InvoiceLine.item_code, InvoiceLine.quantity)
        .join(Invoice, InvoiceLine.invoice_id == Invoice.id)
        .where(Invoice.po_number == invoice.po_number,
               Invoice.status.not_in([InvoiceStatus.DUPLICATE, InvoiceStatus.REJECTED]),
               Invoice.id != (invoice.existing_invoice_id or -1))
    ).all()
    totals: dict[str, Decimal] = {}
    for item_code, quantity in rows:
        totals[item_code] = totals.get(item_code, Decimal(0)) + quantity
    return totals


def check_quantities(session: Session, invoice: InvoiceFacts, purchase_order: PurchaseOrder | None) -> CheckResult:
    citations = [cite(AP_POLICY, "AP-3.2"), cite(AP_POLICY, "AP-4.2")]
    if purchase_order is None:
        return CheckResult("quantities", "Quantities", False, "No PO to compare", ["no purchase order"], citations)
    receipts: list[GoodsReceipt] = list(purchase_order.goods_receipts)
    if not receipts:
        return CheckResult("quantities", "Quantities", False, "No goods receipt yet",
                           [f"no goods receipt exists for {purchase_order.po_number} (AP-3.2)"], citations)
    received = received_by_item(purchase_order)
    invoiced_before = _already_invoiced(session, invoice)
    ordered = {line.item_code: line.quantity for line in purchase_order.lines}
    problems = []
    for line in invoice.lines:
        available = received.get(line.item_code or "", Decimal(0)) - invoiced_before.get(line.item_code or "", 0)
        if line.quantity != available:
            problems.append(f"line {line.line_number} ({line.item_code}): invoiced {line.quantity} but "
                            f"{available} received and not yet invoiced (AP-4.2)")
        elif line.quantity > ordered.get(line.item_code or "", Decimal(0)):
            problems.append(f"line {line.line_number} ({line.item_code}): invoiced {line.quantity} is more than "
                            f"the {ordered.get(line.item_code)} ordered (AP-4.2)")
    receipt_numbers = ", ".join(receipt.grn_number for receipt in receipts)
    if problems:
        return CheckResult("quantities", "Quantities", False, f"Differs from {receipt_numbers}", problems, citations)
    return CheckResult("quantities", "Quantities", True, f"Exact vs {receipt_numbers}", [], citations)


def check_arithmetic(invoice: InvoiceFacts) -> CheckResult:
    citations = [cite(AP_POLICY, "AP-5.1"), cite(AP_POLICY, "AP-5.2"), cite(AP_POLICY, "AP-5.3")]
    problems = []
    for line in invoice.lines:
        expected = (line.quantity * line.unit_price).quantize(ROUNDING)
        if abs(expected - line.line_total) > ROUNDING:
            problems.append(f"line {line.line_number} ({line.item_code}): {line.quantity} × {line.unit_price} = "
                            f"{expected}, but the invoice says {line.line_total} (AP-5.1)")
    line_sum = sum((line.line_total for line in invoice.lines), Decimal("0.00"))
    if abs(line_sum - invoice.subtotal) > ROUNDING:
        problems.append(f"the lines add up to {line_sum}, but the subtotal is {invoice.subtotal} (AP-5.2)")
    if abs(invoice.subtotal + invoice.total_tax - invoice.total_amount) > ROUNDING:
        problems.append(f"subtotal {invoice.subtotal} + GST {invoice.total_tax} does not equal the total "
                        f"{invoice.total_amount} (AP-5.3)")
    if problems:
        return CheckResult("arithmetic", "Invoice maths", False, f"{len(problems)} arithmetic error(s)", problems,
                           citations)
    return CheckResult("arithmetic", "Invoice maths", True, f"Lines = {format_inr(line_sum)}", [], citations)


def check_supplier_status(supplier: Supplier | None) -> CheckResult:
    citations = [cite(SUPPLIER_POLICY, "SM-6.3"), cite(AP_POLICY, "AP-7.8")]
    if supplier is None:
        return CheckResult("supplier_status", "Supplier", False, "Unknown supplier", ["supplier not found"], citations)
    if supplier.status == SupplierStatus.BLOCKED:
        return CheckResult("supplier_status", "Supplier", False, "Supplier is blocked",
                           [f"{supplier.name} is blocked: {supplier.status_reason}"], citations)
    return CheckResult("supplier_status", "Supplier", True, "Active supplier", [], citations)


def run_invoice_checks(session: Session, invoice: InvoiceFacts) -> list[CheckResult]:
    supplier = session.get(Supplier, invoice.supplier_id)
    purchase_order = session.get(PurchaseOrder, invoice.po_number) if invoice.po_number else None
    gst_rates = dict(session.execute(select(Item.item_code, Item.gst_rate_percent)).all())
    return [
        check_three_way_match(invoice, purchase_order),
        check_quantities(session, invoice, purchase_order),
        check_arithmetic(invoice),
        check_gst(invoice, supplier, gst_rates, get_settings().company_state_code),
        check_duplicates(session, invoice),
        check_supplier_status(supplier),
    ]


def routing_the_policy_demands(checks: list[CheckResult]) -> tuple[str, str]:
    """The status ap-policy.pdf AP-7 demands for these check results, and the rule that decides it.
    The most serious problem wins."""
    failed = {check.key for check in checks if not check.passed}
    if "duplicates" in failed:
        return InvoiceStatus.DUPLICATE, cite(AP_POLICY, "AP-6.3")
    if "arithmetic" in failed:
        return InvoiceStatus.EXCEPTION, cite(AP_POLICY, "AP-7.3")
    if "gst" in failed:
        return InvoiceStatus.EXCEPTION, cite(AP_POLICY, "AP-7.7")
    match = next((check for check in checks if check.key == "three_way_match"), None)
    if match and not match.passed and any("AP-3.1" in problem or "no purchase order" in problem
                                          or "quotes no" in problem for problem in match.problems):
        return InvoiceStatus.EXCEPTION, cite(AP_POLICY, "AP-3.1")
    if "supplier_status" in failed:
        return InvoiceStatus.ON_HOLD, cite(AP_POLICY, "AP-7.8")
    if failed & {"three_way_match", "quantities"}:
        return InvoiceStatus.ON_HOLD, cite(AP_POLICY, "AP-7.2")
    return InvoiceStatus.READY_FOR_APPROVAL, cite(AP_POLICY, "AP-7.1")
