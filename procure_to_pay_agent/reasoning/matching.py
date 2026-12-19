"""matching.py - the AP checks, in plain Python with exact decimal maths. No AI here.

  check_invoice_math   AP-5: line totals, subtotal, total
  three_way_match      AP-3 / AP-4: invoice vs purchase order vs goods receipts, line by line
  check_duplicates     AP-6: from the ERP's find_invoices matches
  route                AP-7: the status the policy demands, from the three results above

The agents call these as tools and explain the results; they cannot change the outcome,
because the propose step uses route(), not the model's opinion.
"""

from decimal import Decimal, InvalidOperation

from procure_to_pay_agent.reasoning.rules import PRICE_TOLERANCE_PCT, ROUNDING, cite


def dec(value) -> Decimal | None:
    """'1,234.50' / 1234.5 / Decimal -> Decimal. None or junk -> None."""
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None


def field(record: dict, *names):
    """The first of several names that is present. Invoices from the ERP say 'quantity' and
    'line_number'; older agent output says 'qty' and 'line_no'. Both are accepted."""
    for name in names:
        if record.get(name) not in (None, ""):
            return record[name]
    return None


def invoice_tax(invoice: dict) -> Decimal | None:
    """GST on the invoice: one 'tax' figure, or CGST + SGST + IGST added up."""
    if field(invoice, "tax") is not None:
        return dec(invoice["tax"])
    parts = [dec(invoice.get(name)) for name in ("cgst_amount", "sgst_amount", "igst_amount")]
    return None if all(part is None for part in parts) else sum((part or Decimal(0)) for part in parts)


def _issue(rule: str, message: str, **facts) -> dict:
    return {"rule": rule, "citation": cite(rule), "message": message, **facts}


# ----------------------------------------------------------------- AP-5 arithmetic


def check_invoice_math(invoice: dict) -> dict:
    issues = []
    line_sum = Decimal(0)
    for line in invoice.get("lines", []):
        q, p, t = dec(field(line, "quantity", "qty")), dec(line.get("unit_price")), dec(line.get("line_total"))
        n = field(line, "line_number", "line_no")
        if None in (q, p, t):
            issues.append(_issue("AP-5.1", f"line {n}: quantity, unit price or line total is missing or unreadable",
                                 line_no=n))
            continue
        line_sum += t
        expected = (q * p).quantize(ROUNDING)
        if abs(expected - t) > ROUNDING:
            issues.append(_issue("AP-5.1", f"line {n} ({line.get('item_code')}): {q} × {p} = {expected}, "
                                 f"but the invoice says {t}", line_no=n, expected=str(expected), found=str(t)))
    subtotal, tax = dec(invoice.get("subtotal")), invoice_tax(invoice)
    total = dec(field(invoice, "total_amount", "total"))
    if subtotal is None or abs(line_sum - subtotal) > ROUNDING:
        issues.append(_issue("AP-5.2", f"line totals add up to {line_sum}, but the subtotal is {subtotal}",
                             expected=str(line_sum), found=str(subtotal)))
    if None in (subtotal, tax, total) or abs(subtotal + tax - total) > ROUNDING:
        issues.append(_issue("AP-5.3", f"subtotal {subtotal} + tax {tax} does not equal the total {total}",
                             found=str(total)))
    return {"passed": not issues, "issues": issues, "line_sum": str(line_sum),
            "rules_checked": [cite(r) for r in ("AP-5.1", "AP-5.2", "AP-5.3")]}


# ----------------------------------------------------------------- AP-3 / AP-4 three-way match


def three_way_match(invoice: dict, po: dict, receipts: dict) -> dict:
    """invoice: extracted invoice; po: ERP get_purchase_order; receipts: ERP get_goods_receipts."""
    issues, lines = [], []
    if po.get("supplier_id") != invoice.get("supplier_id"):
        issues.append(_issue("AP-3.1", f"PO {po.get('po_number')} belongs to supplier {po.get('supplier_id')}, "
                             f"not {invoice.get('supplier_id')}"))
    if not receipts.get("goods_receipts"):
        issues.append(_issue("AP-3.2", f"no goods receipt exists for PO {po.get('po_number')}"))
    po_lines = {l["item_code"]: l for l in po.get("lines", [])}
    received = {k: dec(v) for k, v in receipts.get("received_by_item", {}).items()}

    for line in invoice.get("lines", []):
        code, n = line.get("item_code"), field(line, "line_number", "line_no")
        inv_qty, inv_price = dec(field(line, "quantity", "qty")), dec(line.get("unit_price"))
        po_line = po_lines.get(code)
        result = {"line_no": n, "item_code": code, "invoice_qty": str(inv_qty), "invoice_price": str(inv_price),
                  "issues": []}
        if po_line is None:
            result["issues"].append(_issue("AP-4.3", f"line {n}: item {code} is not on PO {po.get('po_number')}",
                                           line_no=n))
        else:
            po_price, po_qty = dec(po_line["unit_price"]), dec(field(po_line, "quantity", "qty"))
            po_line_no = field(po_line, "line_number", "line_no")
            got = received.get(code, Decimal(0))
            variance = ((inv_price - po_price) / po_price * 100).quantize(Decimal("0.01")) if inv_price else None
            result.update({"po_line_no": po_line_no, "po_qty": str(po_qty), "po_price": str(po_price),
                           "received_qty": str(got), "price_variance_pct": str(variance)})
            if variance is None or abs(variance) > PRICE_TOLERANCE_PCT:
                result["issues"].append(_issue(
                    "AP-4.1", f"line {n} ({code}): invoiced unit price {inv_price} is {variance}% vs {po.get('po_number')} line "
                    f"{po_line_no} price {po_price}; the limit is ±{PRICE_TOLERANCE_PCT}%",
                    line_no=n, po_line_no=po_line_no, po_price=str(po_price), invoice_price=str(inv_price),
                    variance_pct=str(variance)))
            if inv_qty != got:
                result["issues"].append(_issue(
                    "AP-4.2", f"line {n} ({code}): invoiced quantity {inv_qty} but {got} received "
                    f"(PO line {po_line_no} ordered {po_qty})",
                    line_no=n, invoice_qty=str(inv_qty), received_qty=str(got), po_qty=str(po_qty)))
            elif inv_qty is not None and inv_qty > po_qty:
                result["issues"].append(_issue("AP-4.2", f"line {n} ({code}): invoiced {inv_qty} exceeds PO quantity "
                                               f"{po_qty}", line_no=n))
        result["passed"] = not result["issues"]
        issues += result["issues"]
        lines.append(result)
    return {"passed": not issues, "issues": issues, "lines": lines,
            "rules_checked": [cite(r) for r in ("AP-3.1", "AP-3.2", "AP-4.1", "AP-4.2", "AP-4.3")]}


# ----------------------------------------------------------------- AP-6 duplicates


def check_duplicates(matches: list[dict]) -> dict:
    """matches: the ERP's find_invoices result (already scoped to the same supplier)."""
    for m in matches:
        reasons = m.get("match_reasons", [])
        rule = "AP-6.1" if ("same supplier and invoice number" in reasons or "identical file" in reasons) else "AP-6.2"
        original = field(m, "reference", "ref")
        return {"is_duplicate": True, "rule": rule, "citation": cite(rule), "original": original,
                "message": f"duplicate of {original} ({m.get('invoice_number')}, {m.get('status')}): "
                           f"{', '.join(reasons)}", "matches": matches}
    return {"is_duplicate": False, "rule": "AP-6.1", "citation": cite("AP-6.1"), "matches": []}


# ----------------------------------------------------------------- AP-7 routing


def route(math: dict | None, match: dict | None, duplicate: dict | None, extraction_ok: bool = True) -> dict:
    """The status the policy demands. Order matters: the most serious problem wins."""
    def out(status, rule, reasons):
        return {"status": status, "rule": rule, "citation": cite(rule), "reasons": reasons}

    if not extraction_ok:
        return out("exception", "AP-7.4", ["the invoice could not be read with confidence"])
    if duplicate and duplicate.get("is_duplicate"):
        return out("duplicate", "AP-6.3", [duplicate["message"]])
    if math and not math["passed"]:
        return out("exception", "AP-7.3", [i["message"] for i in math["issues"]])
    if match is None:
        return out("exception", "AP-3.1", ["no purchase order could be matched"])
    if any(i["rule"] == "AP-3.1" for i in match["issues"]):
        return out("exception", "AP-3.1", [i["message"] for i in match["issues"]])
    if not match["passed"]:
        return out("on_hold", "AP-7.2", [i["message"] for i in match["issues"]])
    return out("ready_for_approval", "AP-7.1", ["PO, goods receipt, prices, quantities and arithmetic all match"])
