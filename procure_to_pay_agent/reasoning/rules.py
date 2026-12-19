"""rules.py - the AP policy rules that code enforces, with the ids used in the company's
Accounts Payable Policy (data/company_documents/ap-policy.pdf).

The numbers here must match the policy document; tests/procure_to_pay_agent/test_reasoning.py checks that,
so the code and the document the agents cite can never drift apart.
"""

from decimal import Decimal

POLICY_FILE = "ap-policy.pdf"

PRICE_TOLERANCE_PCT = Decimal("2")  # AP-4.1: unit price within ±2% of the PO price
QTY_TOLERANCE = Decimal("0")  # AP-4.2: quantity must equal quantity received, exactly
ROUNDING = Decimal("0.01")  # AP-5.x: arithmetic may differ by at most 0.01

RULES = {
    "AP-3.1": "Invoice must quote a valid PO issued to the same supplier",
    "AP-3.2": "Goods must be received (GRN) before an invoice can be approved",
    "AP-4.1": f"Unit price within ±{PRICE_TOLERANCE_PCT}% of the PO unit price",
    "AP-4.2": "Invoiced quantity must equal quantity received, exactly",
    "AP-4.3": "Every invoice line must be on the PO",
    "AP-5.1": "Line total = quantity × unit price (±0.01)",
    "AP-5.2": "Subtotal = sum of line totals (±0.01)",
    "AP-5.3": "Total = subtotal + tax (±0.01)",
    "AP-6.1": "Same supplier and invoice number = duplicate",
    "AP-6.2": "Same supplier, total and invoice date = suspected duplicate",
    "AP-6.3": "A duplicate is recorded as DUPLICATE and never approved",
    "AP-7.1": "All checks pass: READY FOR APPROVAL",
    "AP-7.2": "Price, quantity or not-on-PO failure, or no GRN: ON HOLD",
    "AP-7.3": "Arithmetic failure: EXCEPTION, returned to supplier",
    "AP-7.4": "Data cannot be read with confidence: EXCEPTION for manual keying",
    "AP-7.5": "Only READY FOR APPROVAL invoices may be approved, by a Manager",
    "AP-7.6": "Above INR 5,00,000: two different Managers must approve",
    "AP-7.7": "GST check failure: EXCEPTION, returned to supplier",
    "AP-7.8": "Blocked supplier: never READY FOR APPROVAL",
}


def cite(rule_id: str) -> str:
    """How a policy rule is cited everywhere: 'ap-policy.pdf §AP-4.1'."""
    return f"{POLICY_FILE} §{rule_id}"
