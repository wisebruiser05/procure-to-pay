"""The agent's reasoning rules (procure_to_pay_agent/reasoning, kept for sub-project B): every test invoice
routes the way the AP policy demands. Plain Python only: no AI, no network, no database.

The purchase orders and goods receipts come straight from the company data, shaped the way the
system's API returns them.
"""

import re
from decimal import Decimal

import pytest
from pypdf import PdfReader

from procure_to_pay_agent.reasoning import matching, rules
from procure_to_pay.seed_data import company_data as data
from procure_to_pay.settings import get_settings


def purchase_order_as_the_erp_returns_it(po_number: str) -> dict:
    _, supplier_id, _, ordered, _ = data.purchase_order(po_number)
    return {"po_number": po_number, "supplier_id": supplier_id,
            "lines": [{"line_number": line["line_number"], "item_code": line["item_code"],
                       "quantity": str(line["quantity"]), "unit_price": str(line["unit_price"])}
                      for line in data.purchase_order_lines(supplier_id, ordered)]}


def goods_receipts_as_the_erp_returns_them(po_number: str) -> dict:
    ordered = {line["item_code"]: line["quantity"]
               for line in purchase_order_as_the_erp_returns_it(po_number)["lines"]}
    receipts, received = [], {}
    for grn_number, receipt_po, _, quantities in data.GOODS_RECEIPTS:
        if receipt_po != po_number:
            continue
        receipts.append(grn_number)
        for item_code, quantity in (quantities or ordered).items():
            received[item_code] = received.get(item_code, Decimal(0)) + Decimal(quantity)
    return {"goods_receipts": receipts, "received_by_item": {code: str(qty) for code, qty in received.items()}}


def as_extracted(invoice: dict) -> dict:
    """The invoice as an extractor would return it: everything as text, like words read off a page."""
    return {**{key: str(value) for key, value in invoice.items() if key != "lines"},
            "lines": [{key: str(value) for key, value in line.items()} for line in invoice["lines"]]}


def run_checks(invoice: dict, duplicates=()):
    extracted = as_extracted(invoice)
    purchase_order = purchase_order_as_the_erp_returns_it(extracted["po_number"])
    receipts = goods_receipts_as_the_erp_returns_them(extracted["po_number"])
    arithmetic = matching.check_invoice_math(extracted)
    match = matching.three_way_match(extracted, purchase_order, receipts)
    duplicate = matching.check_duplicates(list(duplicates))
    return arithmetic, match, duplicate, matching.route(arithmetic, match, duplicate)


@pytest.mark.parametrize("name", [name for name in data.SCENARIOS if name != "S3_duplicate_of_S1"])
def test_each_scenario_routes_as_the_policy_demands(name):
    *_, decision = run_checks(data.SCENARIOS[name]["invoice"])
    assert decision["status"] == data.SCENARIOS[name]["expect"], decision


def test_price_5pct_over_quotes_the_po_line_and_variance():
    _, match, _, decision = run_checks(data.SCENARIOS["S2_price_plus_5pct"]["invoice"])
    issue = match["issues"][0]
    assert issue["rule"] == "AP-4.1" and issue["variance_pct"] == "5.00"
    assert str(issue["po_line_no"]) == "1" and issue["po_price"] == "1200.00"
    assert decision["citation"] == "ap-policy.pdf §AP-7.2"


def test_within_tolerance_passes():
    invoice = data.build_invoice("PO-1001", "T-1", "2026-12-08", price_changes={"PAP-A4-500": "326.40"})  # +2.00%
    _, match, _, _ = run_checks(invoice)
    assert match["passed"], match["issues"]


def test_short_receipt_fails_quantity_rule():
    _, match, _, _ = run_checks(data.SCENARIOS["S7_qty_short_vs_grn"]["invoice"])
    assert [issue["rule"] for issue in match["issues"]] == ["AP-4.2"]
    assert "but 80 received" in match["issues"][0]["message"]


def test_maths_error_names_the_line():
    arithmetic, *_ = run_checks(data.SCENARIOS["S6_maths_error"]["invoice"])
    first = arithmetic["issues"][0]
    assert first["rule"] == "AP-5.1" and "15 × 380.00 = 5700.00" in first["message"]


def test_duplicate_wins_over_everything_else():
    earlier = [{"reference": "invoice #2", "invoice_number": "BOS-INV-2041", "status": "ready_for_approval",
                "match_reasons": ["same supplier and invoice number"]}]
    *_, decision = run_checks(data.SCENARIOS["S1_clean_match"]["invoice"], duplicates=earlier)
    assert decision["status"] == "duplicate" and "invoice #2" in decision["reasons"][0]


def test_unreadable_extraction_is_an_exception_not_a_guess():
    assert matching.route(None, None, None, extraction_ok=False)["rule"] == "AP-7.4"


def test_rule_numbers_match_the_printed_policy():
    """Every rule the code cites exists in the PDF the agents quote, and the numbers agree."""
    reader = PdfReader(get_settings().company_documents_folder / rules.POLICY_FILE)
    policy_text = "\n".join(page.extract_text() for page in reader.pages)
    for rule_id in rules.RULES:
        assert re.search(rf"^{re.escape(rule_id)}\s", policy_text, re.M), f"{rule_id} missing from the policy"
    one_line = " ".join(policy_text.split())
    assert f"at most {rules.PRICE_TOLERANCE_PCT}%" in one_line
    assert "zero tolerance" in one_line and rules.QTY_TOLERANCE == 0
