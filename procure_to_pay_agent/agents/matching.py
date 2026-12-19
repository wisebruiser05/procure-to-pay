"""matching.py - Matching: checks a read invoice against the company's records. Exact code, no AI.

Through the MCP server (with the person's agent key) it looks up the purchase order, its supplier, the
goods received and possible duplicates (recorded invoices and ones waiting in Approvals), and asks the
system for its own GST and supplier-status checks. It applies the AP rules in reasoning/ and, for a price
outside the tolerance, quotes the supplier's signed contract (AC2). Every check carries its citations.
"""

from procure_to_pay_agent.harness.audit_steps import StepRecorder
from procure_to_pay_agent.harness.mcp_connection import CompanySystem
from procure_to_pay_agent.problems import ToolFailed
from procure_to_pay_agent.reasoning.matching import check_duplicates, three_way_match
from procure_to_pay_agent.reasoning.rules import cite

SYSTEM_CHECKS = ("gst", "supplier_status")  # the system's own checks Matching takes over as they are


def for_the_system(invoice: dict, supplier_id: str | None) -> dict:
    """The read invoice in the shape the application's invoice tools expect."""
    shaped = {name: value for name, value in invoice.items() if name != "total"}
    for tax in ("cgst_amount", "sgst_amount", "igst_amount"):
        shaped[tax] = shaped.get(tax) or "0.00"
    return {**shaped, "supplier_id": supplier_id, "total_amount": invoice.get("total")}


def check(name: str, passed: bool, problems: list[str], citations: list[str]) -> dict:
    return {"name": name, "passed": passed, "problems": problems, "citations": citations}


class Matching:
    def __init__(self, company: CompanySystem, recorder: StepRecorder):
        self.company, self.recorder = company, recorder

    async def look_up(self, tool: str, arguments: dict):
        return await self.company.call("matching", tool, arguments)

    async def match_invoice(self, state: dict) -> dict:
        invoice, maths = state["invoice"], state.get("maths") or {"passed": True, "issues": [], "rules_checked": []}
        checks = [check("Invoice maths", maths["passed"], [issue["message"] for issue in maths["issues"]],
                        maths.get("rules_checked", []))]
        po_number = invoice.get("po_number") or "(none printed)"
        try:
            po = await self.look_up("get_purchase_order", {"po_number": po_number})
        except ToolFailed as problem:
            checks.append(check("Purchase order", False, [f"no purchase order {po_number} could be found: {problem}"],
                                [cite("AP-3.1")]))
            await self.recorder.record("matching", f"no purchase order {po_number}", "error")
            return {"checks": checks, "matching": {"match": None, "duplicate": None, "system": {}}}

        supplier = await self.look_up("get_supplier", {"supplier_id": po["supplier_id"]})
        same_supplier = supplier.get("gstin") == invoice.get("supplier_gstin")
        claimed = po["supplier_id"] if same_supplier else f"the supplier with GSTIN {invoice.get('supplier_gstin')}"
        receipts = await self.look_up("get_goods_receipts", {"po_number": po_number})
        match = three_way_match({**invoice, "supplier_id": claimed}, po, receipts)
        for issue in match["issues"]:
            if issue["rule"] == "AP-4.1":  # AC2: quote the signed contract next to the PO line
                item_code = next((line["item_code"] for line in match["lines"]
                                  if issue in line["issues"]), None)
                try:
                    contract = await self.look_up("get_contract_price", {"supplier_id": po["supplier_id"],
                                                                         "item_code": item_code})
                    issue["message"] += (f"; the contract ({contract['citation']}) agrees "
                                         f"{contract['agreed_unit_price']} per {contract.get('unit', 'unit')}")
                    issue["contract_citation"] = contract["citation"]
                except ToolFailed:
                    issue["message"] += "; no contract price was found for this item"
        price_and_quantity = [issue for issue in match["issues"] if issue["rule"] != "AP-3.1"]
        checks.append(check("Purchase order and supplier", not any(i["rule"] == "AP-3.1" for i in match["issues"]),
                            [i["message"] for i in match["issues"] if i["rule"] == "AP-3.1"], [cite("AP-3.1")]))
        checks.append(check("Goods received, prices and quantities", not price_and_quantity,
                            [i["message"] for i in price_and_quantity],
                            [cite(rule) for rule in ("AP-3.2", "AP-4.1", "AP-4.2", "AP-4.3")] +
                            [i["contract_citation"] for i in price_and_quantity if "contract_citation" in i]))

        duplicate, system = None, {}
        if same_supplier:
            shaped = for_the_system(invoice, po["supplier_id"])
            found = await self.look_up("find_duplicate_invoices", {"invoice": shaped})
            duplicate = check_duplicates(found.get("possible_duplicates", []))
            checks.append(check("Not a duplicate", not duplicate["is_duplicate"],
                                [duplicate["message"]] if duplicate["is_duplicate"] else [],
                                [cite(rule) for rule in ("AP-6.1", "AP-6.2", "AP-6.3")]))
            answer = await self.look_up("check_invoice", {"invoice": shaped})
            system = {item["key"]: item for item in answer.get("checks", []) if item["key"] in SYSTEM_CHECKS}
            for item in system.values():
                checks.append(check(item["title"], item["passed"], item["problems"], item["citations"]))
        failed = sum(not item["passed"] for item in checks)
        await self.recorder.record("matching", f"{len(checks)} checks, {failed} failed", "success",
                                   {"po_number": po_number, "failed": [item["name"] for item in checks if not item["passed"]]})
        return {"checks": checks, "matching": {"match": match, "duplicate": duplicate, "system": system,
                                               "supplier_id": po["supplier_id"] if same_supplier else None}}
