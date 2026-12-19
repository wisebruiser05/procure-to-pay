"""gst_checks.py - the GST checks of gst-invoice-compliance-guide.pdf, in plain Python.

  GST-2  the supplier's GSTIN: valid format and check character, same as the supplier master,
         state code matches the supplier's state
  GST-3  the right kind of GST: CGST + SGST in equal halves inside Maharashtra, IGST from other states
  GST-4  the right amount: each line's value x its item's GST rate, within INR 1.00 for rounding
"""

from decimal import Decimal

from procure_to_pay.database.tables import Supplier
from procure_to_pay.seed_data.gstin_numbers import gstin_problems
from procure_to_pay.services.check_result import GST_GUIDE, CheckResult, cite
from procure_to_pay.services.invoice_facts import InvoiceFacts

ROUNDING_ALLOWANCE = Decimal("1.00")  # GST-4.2
TWO_PLACES = Decimal("0.01")


def expected_gst(invoice: InvoiceFacts, gst_rate_by_item: dict[str, Decimal], same_state: bool) -> dict:
    """The GST the invoice should charge, worked out per GST rate (GST-4.1)."""
    taxable_by_rate: dict[Decimal, Decimal] = {}
    for line in invoice.lines:
        rate = gst_rate_by_item.get(line.item_code or "", Decimal("18"))
        taxable_by_rate[rate] = taxable_by_rate.get(rate, Decimal("0")) + line.line_total
    cgst = sgst = igst = Decimal("0.00")
    for rate, taxable in taxable_by_rate.items():
        if same_state:
            half = (taxable * rate / 200).quantize(TWO_PLACES)
            cgst, sgst = cgst + half, sgst + half
        else:
            igst += (taxable * rate / 100).quantize(TWO_PLACES)
    return {"cgst": cgst, "sgst": sgst, "igst": igst, "rates": sorted(taxable_by_rate)}


def check_gst(invoice: InvoiceFacts, supplier: Supplier | None, gst_rate_by_item: dict[str, Decimal],
              buyer_state_code: str = "27") -> CheckResult:
    problems: list[str] = []
    citations = [cite(GST_GUIDE, "GST-2.1"), cite(GST_GUIDE, "GST-2.2"), cite(GST_GUIDE, "GST-3.1"),
                 cite(GST_GUIDE, "GST-3.2"), cite(GST_GUIDE, "GST-4.1")]
    if supplier is None:
        return CheckResult("gst", "GST", False, "Supplier unknown", [f"there is no supplier '{invoice.supplier_id}'"],
                           citations)

    # GST-2: the GSTIN
    printed_gstin = invoice.supplier_gstin or ""
    if not printed_gstin:
        problems.append("the invoice does not show the supplier's GSTIN (GST-5)")
    else:
        problems += [f"GSTIN {printed_gstin}: {problem} (GST-2.1)" for problem in gstin_problems(printed_gstin)]
        if printed_gstin != supplier.gstin:
            problems.append(f"the invoice shows GSTIN {printed_gstin} but the supplier master has {supplier.gstin} "
                            "(GST-2.2)")
    if supplier.gstin[:2] != supplier.state_code:
        problems.append(f"the supplier's GSTIN state code {supplier.gstin[:2]} does not match its state "
                        f"{supplier.state_code} (GST-2.3)")

    # GST-3: which GST
    same_state = supplier.state_code == invoice.place_of_supply_state_code == buyer_state_code
    if same_state and invoice.igst_amount:
        problems.append("the supplier is in the same state, so it must charge CGST + SGST, not IGST "
                        "(GST-3.1)")
    if not same_state and (invoice.cgst_amount or invoice.sgst_amount):
        problems.append("the supplier is in another state, so it must charge IGST, not CGST/SGST (GST-3.2)")
    if same_state and abs(invoice.cgst_amount - invoice.sgst_amount) > TWO_PLACES:
        problems.append(f"CGST {invoice.cgst_amount} and SGST {invoice.sgst_amount} must be equal halves (GST-3.1)")

    # GST-4: how much GST
    expected = expected_gst(invoice, gst_rate_by_item, same_state)
    expected_total = expected["cgst"] + expected["sgst"] + expected["igst"]
    if abs(invoice.total_tax - expected_total) > ROUNDING_ALLOWANCE:
        problems.append(f"GST charged is {invoice.total_tax} but the item GST rates give {expected_total} (GST-4.1)")

    rates = "/".join(f"{rate.normalize():f}%" for rate in expected["rates"])
    kind = f"CGST+SGST {rates}" if same_state else f"IGST {rates}"
    route = f"{supplier.state_code} → {buyer_state_code}"
    if problems:
        return CheckResult("gst", "GST", False, f"{len(problems)} GST problem(s)", problems, citations)
    return CheckResult("gst", "GST", True, f"{kind} · state {route}", [], citations)
