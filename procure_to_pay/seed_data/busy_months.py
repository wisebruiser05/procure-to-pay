"""busy_months.py - nine busy months of purchasing at Acme Manufacturing (April to December 2026).

Writes, the same way every time (a fixed random seed), what a real accounts-payable team would have
left behind: purchase orders placed by the two buyers, goods arriving (sometimes in two deliveries),
supplier invoices read by the agent, sent by an Analyst and decided by the Manager. Most invoices
simply match and are approved; some go on hold (a price above the contract, goods not yet received,
more invoiced than delivered) and are released later when the credit note or the goods arrive; a few
have a maths mistake and are returned, arrive twice, or are rejected.

Each invoice is told as a STORY (a dictionary) that the loader turns into the invoice, its change
requests and its audit lines. Four stories are hand-picked for the demo (SHOWCASE).

Used in two steps, because building an invoice needs the purchase orders to exist first:
    plan = plan_orders(suppliers, catalogue, items, reserved_invoice_numbers)   # orders and deliveries
    stories = write_stories(plan, build_invoice, suppliers)                    # the invoices
"""

import random
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

from procure_to_pay.formatting import format_inr
from procure_to_pay.settings import INDIA

FIRST_DAY, LAST_DAY = date(2026, 4, 1), date(2026, 12, 18)  # the demo's "today" is Saturday 19 December
# Office holidays in Pune, 2026 (no invoices are processed on these days).
HOLIDAYS = {date(2026, 4, 3), date(2026, 4, 14), date(2026, 5, 1), date(2026, 9, 14), date(2026, 10, 2),
            date(2026, 10, 20), date(2026, 11, 9), date(2026, 11, 10), date(2026, 11, 24), date(2026, 12, 25)}
BUYERS = ("EMP-101", "EMP-105")  # Neha Kulkarni, Arvind Menon
ANALYSTS = ("EMP-102", "EMP-103", "EMP-106")  # Asha Rao, Vikram Joshi, Farah Khan (joined in August)
FARAH_JOINED = date(2026, 8, 3)
MANAGER = "EMP-104"
TEXT_MODEL, VISION_MODEL = "openai/gpt-oss-120b", "qwen2.5-vl-7b-instruct"
READY_REASON = "PO, goods receipt, prices, quantities and arithmetic all match (ap-policy.pdf §AP-7.1)."
NUMBER_OF_ORDERS = 140

# How often each supplier is ordered from (packaging and fasteners every week, chemicals now and then).
ORDER_WEIGHTS = {"SUP-001": 6, "SUP-002": 9, "SUP-003": 10, "SUP-004": 5, "SUP-005": 6, "SUP-006": 5, "SUP-007": 3,
                 "SUP-009": 8, "SUP-010": 9, "SUP-011": 5, "SUP-012": 6, "SUP-013": 5, "SUP-014": 3, "SUP-015": 5,
                 "SUP-016": 5}
LAST_ORDER_DAY = {"SUP-007": date(2026, 10, 15), "SUP-014": date(2026, 11, 20)}  # blocked later
# How each supplier numbers its invoices: (pattern, number on 1 April, numbers used per day).
INVOICE_SERIES = {
    "SUP-001": ("BOS-INV-{:04d}", 1690, 1.8), "SUP-002": ("ICP-INV-{:04d}", 7400, 1.4),
    "SUP-003": ("GFP-INV-{:04d}", 3080, 0.9), "SUP-004": ("VTE-INV-{:04d}", 790, 0.5),
    "SUP-005": ("DSG/26-27/{:03d}", 15, 0.45), "SUP-006": ("PPT-{:04d}", 380, 0.25),
    "SUP-007": ("NLC-{:d}", 160, 0.2), "SUP-009": ("SF/26-27/{:04d}", 101, 0.6),
    "SUP-010": ("SCB-{:05d}", 10240, 1.1), "SUP-011": ("KSPL-26-{:04d}", 320, 0.7),
    "SUP-012": ("NCC/INV/{:04d}", 1450, 0.9), "SUP-013": ("RSP-{:03d}", 101, 0.3),
    "SUP-014": ("GIC/26-27/{:03d}", 12, 0.35), "SUP-015": ("AHI-{:04d}", 2210, 0.5),
    "SUP-016": ("VLP/{:04d}/26-27", 187, 0.4),
}
CANCEL_NOTES = [
    "Cancelled: ordered twice by mistake; the same goods are on {other}.",
    "Cancelled: the supplier could not deliver before the line shutdown; re-ordered on {other}.",
    "Cancelled at the supplier's request: item discontinued; replacement ordered on {other}.",
]
REJECTION_NOTES = [
    "The invoice is billed to our Chennai depot's GSTIN, not to Pune. Ask the supplier to re-issue it to the "
    "Pune unit.",
    "Wrong PO quoted on the invoice: these goods were ordered on a different PO. Ask the supplier for a "
    "corrected invoice.",
    "Sent twice by mistake: the same invoice is already waiting in the approvals queue.",
    "The invoice copy is unsigned and has no IRN/QR code; e-invoicing applies to this supplier. Ask for the "
    "e-invoice.",
    "Freight is charged separately on this invoice but the PO is on delivered terms. Ask for a revised invoice.",
]


def cite(rule: str) -> str:
    return f"ap-policy.pdf §{rule}"


def is_working_day(day: date) -> bool:
    return day.weekday() < 5 and day not in HOLIDAYS


def working_days_after(day: date, count: int) -> date:
    while count > 0:
        day += timedelta(days=1)
        count -= is_working_day(day)
    return day


def next_working_day(day: date) -> date:
    while not is_working_day(day):
        day += timedelta(days=1)
    return day


def money(value) -> Decimal:
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass
class Order:
    po_number: str
    supplier_id: str
    order_date: date
    lines: list  # [(item_code, quantity)]
    buyer: str
    lead_days: int | None = None  # working days until delivery; None: 3 to 10
    invoice_first: bool = False  # the supplier's invoice reaches AP before the goods arrive
    status: str = "open"
    note: str = ""
    deliveries: list = field(default_factory=list)  # [(grn_number, received date, {item_code: quantity})]


@dataclass
class Plan:
    orders: list
    invoices: list  # invoice plans, turned into stories by write_stories
    showcase: dict


class Generator:
    def __init__(self, suppliers: list[dict], catalogue: dict, items: dict, reserved: set, seed: int = 2026):
        self.random = random.Random(seed)
        self.suppliers = {supplier["id"]: supplier for supplier in suppliers}
        self.catalogue, self.items = catalogue, items
        self.used_numbers = set(reserved)  # (supplier_id, invoice number) already taken

    # ------------------------------------------------------------------ small helpers

    def pick_working_day(self, start: date, end: date) -> date:
        days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
        return self.random.choice([day for day in days if is_working_day(day)])

    def moment(self, day: date, earliest=(9, 40), latest=(18, 20)) -> datetime:
        first, last = earliest[0] * 60 + earliest[1], latest[0] * 60 + latest[1]
        minute = self.random.randint(first, last)
        return datetime.combine(day, time(minute // 60, minute % 60, self.random.randint(0, 59)), tzinfo=INDIA)

    def quantity(self, unit: str, price: Decimal) -> int:
        if price >= 20000:
            return self.random.choice([1, 2, 2, 3, 4])
        choices = {"piece": [20, 25, 40, 50, 60, 75, 100, 120, 150, 200, 250, 500], "pair": [20, 24, 30, 40, 50, 60, 80],
                   "box": [5, 6, 8, 10, 12, 15, 20, 25, 30, 40], "pack": [4, 5, 6, 8, 10, 12, 15, 20, 25],
                   "roll": [20, 24, 30, 40, 50, 60, 80, 100], "can": [4, 5, 6, 8, 10, 12, 15, 20],
                   "coil": [4, 5, 6, 8, 10, 12, 15], "metre": [100, 150, 200, 250, 300, 500],
                   "set": [5, 6, 8, 10, 12, 20], "tin": [6, 10, 12, 20, 24], "drum": [2, 3, 4, 5, 6],
                   "carboy": [2, 3, 4, 6], "bucket": [2, 4, 5, 6], "barrel": [1, 2, 3], "kg": [50, 100, 150, 200]}
        options = choices.get(unit, [5, 10, 20, 25, 50])
        if price < 100 and unit == "piece":
            options = [200, 250, 300, 500, 750, 1000, 1500, 2000]
        return self.random.choice(options)

    def invoice_number(self, supplier_id: str, invoice_date: date) -> str:
        pattern, start, per_day = INVOICE_SERIES[supplier_id]
        number = start + int((invoice_date - FIRST_DAY).days * per_day) + self.random.randint(0, 2)
        while (supplier_id, pattern.format(number)) in self.used_numbers:
            number += 1
        self.used_numbers.add((supplier_id, pattern.format(number)))
        return pattern.format(number)

    def analyst(self, day: date) -> str:
        if day < FARAH_JOINED:
            return self.random.choice(ANALYSTS[:2])
        return self.random.choices(ANALYSTS, weights=[5, 4, 3])[0]

    # ------------------------------------------------------------------ orders and deliveries

    def place_orders(self) -> list[Order]:
        suppliers = list(ORDER_WEIGHTS)
        orders = []
        while len(orders) < NUMBER_OF_ORDERS:
            supplier_id = self.random.choices(suppliers, weights=[ORDER_WEIGHTS[s] for s in suppliers])[0]
            order_date = self.pick_working_day(FIRST_DAY, date(2026, 12, 11))
            if order_date > LAST_ORDER_DAY.get(supplier_id, LAST_DAY):
                continue
            codes = list(self.catalogue[supplier_id])
            chosen = self.random.sample(codes, k=min(len(codes), self.random.choices([1, 2, 3, 4], [3, 4, 3, 1])[0]))
            lines = [(code, self.quantity(self.items[code]["unit_of_measure"], self.items[code]["agreed_unit_price"]))
                     for code in chosen]
            orders.append(Order("", supplier_id, order_date, lines, self.random.choice(BUYERS)))
        # Ganga's last order: delivered on 2 December, its invoice reaches AP after the block of 3 December.
        orders.append(Order("", "SUP-014", date(2026, 11, 20), [("DEG-SOL-20L", 12), ("IPA-99-20L", 8)], BUYERS[1],
                            lead_days=7))
        # Shivneri bills a large carton order as soon as it ships; the trucks reach Pune two weeks later.
        orders.append(Order("", "SUP-010", date(2026, 11, 2), [("BOX-5PLY-M", 1500), ("BOX-5PLY-L", 800),
                                                               ("PTN-CRG-24", 600)], BUYERS[0], lead_days=12,
                            invoice_first=True))
        orders.sort(key=lambda order: (order.order_date, order.supplier_id))
        for number, order in enumerate(orders, start=611):
            order.po_number = f"PO-{number:04d}"
        return orders

    def deliver(self, orders: list[Order]) -> None:
        """Goods arrive 3 to 10 working days after the order; about a quarter come in two deliveries."""
        cancelled = self.random.sample([order for order in orders if order.order_date < date(2026, 11, 1)], 3)
        receipts = []
        for order in orders:
            if order in cancelled:
                continue
            first = working_days_after(order.order_date, order.lead_days or self.random.randint(3, 10))
            if order.lead_days is None and self.random.random() < 0.25 and any(quantity >= 10 for _, quantity in order.lines):
                partial = {code: quantity for code, quantity in order.lines}
                code, quantity = next((code, quantity) for code, quantity in order.lines if quantity >= 10)
                partial[code] = int(quantity * self.random.choice([0.5, 0.6, 0.75, 0.8]))
                rest = {code: quantity - partial[code]}
                second = working_days_after(first, self.random.randint(5, 12))
                receipts += [(first, order, partial), (second, order, rest)]
            else:
                receipts.append((first, order, dict(order.lines)))
        receipts = [receipt for receipt in receipts if receipt[0] <= LAST_DAY]
        receipts.sort(key=lambda receipt: (receipt[0], receipt[1].po_number))
        for number, (received, order, quantities) in enumerate(receipts, start=4611):
            order.deliveries.append((f"GRN-{number:04d}", received, quantities))
        for position, order in enumerate(cancelled):
            replacement = next(other for other in orders if other.supplier_id == order.supplier_id
                               and other.order_date > order.order_date and other not in cancelled) \
                if any(other.supplier_id == order.supplier_id and other.order_date > order.order_date
                       for other in orders) else None
            order.status = "cancelled"
            order.note = CANCEL_NOTES[position].format(other=replacement.po_number if replacement else "a new order")

    # ------------------------------------------------------------------ invoice plans

    def plan_invoices(self, orders: list[Order]) -> list[dict]:
        plans = []
        for order in orders:
            if order.status == "cancelled" or not order.deliveries:
                continue
            ordered = dict(order.lines)
            two_deliveries = len(order.deliveries) == 2
            whole_order_early = order.invoice_first or (
                not two_deliveries and order.supplier_id not in LAST_ORDER_DAY and not order.lead_days
                and self.random.random() < 0.07)
            if whole_order_early:  # the invoice arrives before the goods: on hold until the GRN is recorded
                grn, received, _ = order.deliveries[0]
                invoice_date = working_days_after(order.order_date, self.random.randint(1, 3))
                uploaded = working_days_after(invoice_date, self.random.randint(1, 2))
                if working_days_after(uploaded, 3) < received:  # still not here when the Manager decides
                    plans.append({"kind": "goods_not_received", "order": order, "invoice_date": invoice_date,
                                  "uploaded": uploaded, "quantities": ordered, "grn": grn, "grn_date": received})
                    continue
            if two_deliveries and self.random.random() < 0.4:  # billed in full after the first delivery
                (grn, received, partial), (second_grn, second_received, _) = order.deliveries
                invoice_date = received - timedelta(days=self.random.randint(0, 2))
                uploaded = working_days_after(max(invoice_date, received), self.random.randint(1, 3))
                if uploaded < second_received:
                    short_code = next(code for code in partial if partial[code] < ordered[code])
                    plans.append({"kind": "more_than_received", "order": order, "invoice_date": invoice_date,
                                  "uploaded": uploaded, "quantities": ordered, "grn": grn, "received": partial,
                                  "short_code": short_code, "second_grn": second_grn,
                                  "second_received": second_received})
                    continue
            for grn, received, quantities in order.deliveries:
                invoice_date = max(order.order_date + timedelta(days=1), received - timedelta(days=self.random.randint(0, 3)))
                uploaded = working_days_after(max(invoice_date, received), self.random.randint(1, 3))
                plans.append({"kind": "per_delivery", "order": order, "invoice_date": invoice_date,
                              "uploaded": uploaded, "quantities": quantities, "grn": grn})
        plans = [plan for plan in plans if plan["uploaded"] <= LAST_DAY]
        plans.sort(key=lambda plan: (plan["uploaded"], plan["order"].po_number))
        for plan in plans:
            if plan["kind"] == "per_delivery":
                plan["kind"] = self.random.choices(["clean", "price", "maths", "rejected"], weights=[86.5, 7, 3, 3.5])[0]
                if plan["order"].supplier_id == "SUP-014" and plan["uploaded"] >= date(2026, 12, 3):
                    plan["kind"] = "supplier_blocked"
            plan["invoice_number"] = self.invoice_number(plan["order"].supplier_id, plan["invoice_date"])
            plan["analyst"] = self.analyst(plan["uploaded"])
            if plan["kind"] == "price":
                code = self.random.choice([code for code, _ in plan["order"].lines if code in plan["quantities"]])
                price = self.items[code]["agreed_unit_price"]
                raised = money(price * Decimal(str(1 + self.random.uniform(0.03, 0.065))))
                plan["price_changes"] = {code: str(raised.quantize(Decimal("1")) if raised > 100 else raised)}
            if plan["kind"] == "maths":
                code = next(iter(plan["quantities"]))
                correct = money(Decimal(plan["quantities"][code]) * self.items[code]["agreed_unit_price"])
                plan["wrong_line_totals"] = {code: str(correct + self.random.choice([Decimal(100), Decimal(1000),
                                                                                    Decimal(-100), Decimal(900)]))}
        # Every second maths mistake comes back as a corrected invoice 6 to 12 working days later.
        for plan in [plan for plan in plans if plan["kind"] == "maths"][::2]:
            corrected_date = working_days_after(plan["uploaded"], self.random.randint(5, 10))
            uploaded = working_days_after(corrected_date, 1)
            if uploaded <= date(2026, 12, 15):
                plans.append({**plan, "kind": "corrected", "invoice_date": corrected_date, "uploaded": uploaded,
                              "invoice_number": self.invoice_number(plan["order"].supplier_id, corrected_date),
                              "analyst": self.analyst(uploaded), "replaces": plan["invoice_number"]})
                plans[-1].pop("wrong_line_totals", None)
        # A few invoices arrive twice: the copy is caught as a duplicate 2 to 6 weeks later.
        approved_before_november = [plan for plan in plans if plan["kind"] == "clean" and plan["uploaded"] < date(2026, 11, 1)
                                    and plan["order"].supplier_id not in LAST_ORDER_DAY]
        for original in self.random.sample(approved_before_november, 4):
            uploaded = next_working_day(original["uploaded"] + timedelta(days=self.random.randint(14, 40)))
            plans.append({**original, "kind": "duplicate", "uploaded": uploaded, "analyst": self.analyst(uploaded),
                          "original_uploaded": original["uploaded"]})
        plans.sort(key=lambda plan: (plan["uploaded"], plan["invoice_number"]))
        # The newest few are still waiting for the Manager.
        for plan in [plan for plan in plans if plan["kind"] in ("clean", "price")][-5:]:
            plan["pending"] = True
        return plans

    # ------------------------------------------------------------------ the four demo cases

    def showcase(self, orders: list[Order], plans: list[dict]) -> dict:
        """Pick (and if needed shape) one invoice of each story the demo walks through."""
        def first(kind: str, supplier_id: str | None = None, **conditions) -> dict:
            for plan in plans:
                if plan["kind"] == kind and (supplier_id is None or plan["order"].supplier_id == supplier_id) and \
                        all(test(plan) for test in conditions.values()) and not plan.get("pending"):
                    return plan
            raise LookupError(f"no {kind} invoice for the showcase")

        return {
            "released_after_goods_arrived": first("goods_not_received",
                                                  before=lambda plan: date(2026, 10, 1) <= plan["grn_date"] <= date(2026, 12, 10))["invoice_number"],
            "duplicate_caught": first("duplicate")["invoice_number"],
            "supplier_blocked": first("supplier_blocked")["invoice_number"],
            "credit_note_settled": first("price", before=lambda plan: date(2026, 9, 1) <= plan["uploaded"] < date(2026, 11, 10))
            ["invoice_number"],
        }


def plan_orders(suppliers: list[dict], catalogue: dict, items: dict, reserved: set) -> Plan:
    generator = Generator(suppliers, catalogue, items, reserved)
    orders = generator.place_orders()
    generator.deliver(orders)
    plans = generator.plan_invoices(orders)
    for order in orders:  # an order is closed once everything ordered has arrived and been invoiced
        received = sum(sum(quantities.values()) for _, _, quantities in order.deliveries)
        if order.status != "cancelled" and received == sum(quantity for _, quantity in order.lines) and \
                order.deliveries[-1][1] < date(2026, 12, 1):
            order.status = "closed"
    plan = Plan(orders, plans, generator.showcase(orders, plans))
    plan.generator = generator
    return plan


# ---------------------------------------------------------------------------------- stories


def checks_for(problem: str | None, reason: str) -> list[dict]:
    """The five checks the agent's Matching step makes, with the failed one carrying the reason."""
    failed = {"arithmetic": "Invoice maths", "price": "Goods received, prices and quantities",
              "quantity": "Goods received, prices and quantities",
              "no_goods_receipt": "Goods received, prices and quantities", "duplicate": "Not a duplicate",
              "blocked": "Supplier not blocked", "cancelled_order": "Purchase order and supplier"}.get(problem or "")
    names = [("Invoice maths", ["AP-5.1", "AP-5.2", "AP-5.3"]), ("Purchase order and supplier", ["AP-3.1"]),
             ("Goods received, prices and quantities", ["AP-3.2", "AP-4.1", "AP-4.2", "AP-4.3"]),
             ("Not a duplicate", ["AP-6.1", "AP-6.2", "AP-6.3"]), ("Supplier not blocked", ["AP-7.8"])]
    checks = []
    for name, rules in names:
        is_failed = name == failed or (problem == "cancelled_order" and name == "Supplier not blocked")
        problems = [reason.split(" (ap-policy.pdf")[0]] if is_failed else []
        citations = [cite(rule) for rule in rules]
        contract = re.search(r"contract-[\w-]+\.pdf §[\d.]+", reason)
        if is_failed and problem == "price" and contract:
            citations.append(contract.group(0))
        checks.append({"name": name, "passed": not is_failed, "problems": problems, "citations": citations})
    return checks


# The rule the agent's routing step cites first, as the real Supervisor does (reasoning/matching.py route()).
ROUTING_RULE = {None: "AP-7.1", "price": "AP-7.2", "quantity": "AP-7.2", "no_goods_receipt": "AP-7.2",
                "arithmetic": "AP-7.3", "duplicate": "AP-6.3", "blocked": "AP-7.8", "cancelled_order": "AP-3.1"}


def citations_for(problem: str | None, checks: list[dict]) -> list[str]:
    failed = [citation for check in checks if not check["passed"] for citation in check["citations"]]
    usual = [cite("AP-4.1"), cite("AP-4.2")] if problem is None else []
    return list(dict.fromkeys([cite(ROUTING_RULE[problem]), *failed, *usual]))


def proposal_for(status: str) -> str:
    return {"approved": "ready_for_approval"}.get(status, status)


class StoryWriter:
    def __init__(self, generator: Generator, build_invoice, suppliers: list[dict]):
        self.random = generator.random
        self.generator = generator
        self.build_invoice = build_invoice
        self.suppliers = {supplier["id"]: supplier for supplier in suppliers}

    def run_id(self) -> str:
        return "run-" + f"{self.random.getrandbits(64):016x}"

    def reading(self, line_count: int) -> dict:
        """How the agent read the file: mostly PDF text, sometimes a scan or a phone photo."""
        how = self.random.choices(["text", "scan", "photo"], weights=[80, 14, 6])[0]
        pages = 1 if line_count <= 12 else 2
        if how == "text":
            return {"kind": "pdf", "pages": pages, "model": TEXT_MODEL, "how": f"read {pages} page{'s' * (pages > 1)} from the PDF text",
                    "tokens": 1500 + 140 * line_count + self.random.randint(0, 600),
                    "duration_ms": self.random.randint(700, 2600)}
        if how == "scan":
            pages = max(pages, self.random.choice([1, 2]))
            return {"kind": "pdf", "pages": pages, "model": VISION_MODEL,
                    "how": f"read {pages} page{'s' * (pages > 1)} with the vision model",
                    "tokens": 2600 + 900 * pages + 120 * line_count, "duration_ms": self.random.randint(9000, 26000)}
        return {"kind": "jpeg", "pages": 1, "model": VISION_MODEL, "how": "read 1 page with the vision model",
                "tokens": 3100 + 120 * line_count, "duration_ms": self.random.randint(11000, 28000)}

    def timing(self, uploaded_day: date, pending: bool = False) -> dict:
        uploaded = self.generator.moment(uploaded_day, latest=(17, 50))
        sent = uploaded + timedelta(minutes=self.random.randint(2, 25), seconds=self.random.randint(0, 59))
        if pending:
            return {"uploaded_at": uploaded, "sent_at": sent, "decided_at": None}
        if self.random.random() < 0.55 and sent.hour < 16:
            decided = sent + timedelta(minutes=self.random.randint(25, 200))
        else:
            decided = self.generator.moment(working_days_after(uploaded_day, self.random.choice([1, 1, 2, 3])),
                                            earliest=(10, 5), latest=(17, 40))
        if decided.date() > LAST_DAY:
            decided = sent + timedelta(minutes=self.random.randint(40, 120))
        return {"uploaded_at": uploaded, "sent_at": sent, "decided_at": decided}

    def follow_up_day(self, earliest: date) -> date:
        return working_days_after(earliest, self.random.randint(0, 1))

    def story(self, plan: dict) -> dict:
        order = plan["order"]
        supplier = self.suppliers[order.supplier_id]
        invoice = self.build_invoice(order.po_number, plan["invoice_number"], plan["invoice_date"].isoformat(),
                                     quantities=plan["quantities"], price_changes=plan.get("price_changes"),
                                     wrong_line_totals=plan.get("wrong_line_totals"))
        kind = plan["kind"]
        pending = plan.get("pending", False)
        story = {"invoice": invoice, "analyst": plan["analyst"], "run_id": self.run_id(),
                 "reading": self.reading(len(invoice["lines"])), **self.timing(plan["uploaded"], pending),
                 "decision": "pending" if pending else "applied", "decision_note": "", "follow_ups": [],
                 "problem": None, "reason": READY_REASON, "status": "approved"}
        line_of = {line["item_code"]: line for line in invoice["lines"]}

        if kind == "price":
            code, raised = next(iter(plan["price_changes"].items()))
            agreed = self.generator.items[code]["agreed_unit_price"]
            percent = (Decimal(raised) - agreed) / agreed * 100
            number = line_of[code]["line_number"]
            story.update(problem="price", status="on_hold", reason=(
                f"Line {number} ({code}): invoiced unit price {raised} is {percent:.2f}% above {order.po_number} line "
                f"{number} price {agreed} and the contract price {agreed} ({supplier['contract_document']} §3.1); the "
                "limit is ±2% (ap-policy.pdf §AP-4.1). Buyer to ask for a credit note."))
            settled = story["decided_at"] and story["decided_at"].date() < date(2026, 11, 25)
            if settled:
                difference = (Decimal(raised) - agreed) * line_of[code]["quantity"]
                with_tax = money(difference * (1 + self.generator.items[code]["gst_rate_percent"] / 100))
                note_number = f"CN/26-27/{self.random.randint(11, 96):03d}"
                day = self.follow_up_day(working_days_after(story["decided_at"].date(), self.random.randint(4, 9)))
                story["follow_ups"].append(self.status_change(day, (
                    f"Credit note {note_number} from {supplier['name']} for {format_inr(with_tax)} covers the price "
                    f"difference on line {number}; the net price now matches {order.po_number} and the contract "
                    "(ap-policy.pdf §AP-4.1, §AP-10)."), story["analyst"], story["decided_at"]))
        elif kind == "goods_not_received":
            story.update(problem="no_goods_receipt", status="on_hold", reason=(
                f"No goods receipt exists yet for {order.po_number}: goods must be received before the invoice "
                "can be approved (ap-policy.pdf §AP-3.2)."))
            if plan["grn_date"] <= date(2026, 12, 16):
                receipt = self.goods_receipt(plan["grn_date"], order, plan["grn"], plan["quantities"])
                story["follow_ups"].append(receipt)
                story["follow_ups"].append(self.status_change(self.follow_up_day(plan["grn_date"]), (
                    f"{plan['grn']} recorded on {plan['grn_date']:%d %b %Y}: everything on {order.po_number} has been "
                    "received, so the three-way match now passes (ap-policy.pdf §AP-3.2, §AP-10)."), story["analyst"],
                    max(receipt["decided_at"], story["decided_at"])))
        elif kind == "more_than_received":
            code = plan["short_code"]
            number = line_of[code]["line_number"]
            story.update(problem="quantity", status="on_hold", reason=(
                f"Line {number} ({code}): invoiced quantity {plan['quantities'][code]} but only {plan['received'][code]} "
                f"received on {plan['grn']} (ap-policy.pdf §AP-4.2). The balance is still to be delivered."))
            if plan["second_received"] <= date(2026, 12, 16):
                story["follow_ups"].append(self.status_change(self.follow_up_day(plan["second_received"]), (
                    f"The balance of line {number} arrived on {plan['second_grn']} ({plan['second_received']:%d %b %Y}); "
                    "the invoiced quantity now equals the quantity received (ap-policy.pdf §AP-4.2, §AP-10)."),
                    story["analyst"], max(story["decided_at"], self.generator.moment(plan["second_received"],
                                                                                    earliest=(15, 0), latest=(16, 0)))))
        elif kind == "maths":
            code, wrong = next(iter(plan["wrong_line_totals"].items()))
            line = line_of[code]
            correct = money(line["quantity"] * line["unit_price"])
            story.update(problem="arithmetic", status="exception", reason=(
                f"Line {line['line_number']} ({code}): {line['quantity']} x {line['unit_price']} = {correct:,.2f} but the "
                f"invoice says {Decimal(wrong):,.2f} (ap-policy.pdf §AP-5.1). Returned to {supplier['name']} for a "
                "corrected invoice (§AP-7.3)."))
        elif kind == "corrected":
            story["reason"] = (f"Corrected invoice replacing {plan['replaces']}, which was returned for a maths "
                               f"mistake. {READY_REASON}")
        elif kind == "duplicate":
            story.update(problem="duplicate", status="duplicate", reason=(
                f"Duplicate of invoice {plan['invoice_number']} recorded on {plan['original_uploaded']:%d %b %Y} and "
                "already approved: same supplier and invoice number (ap-policy.pdf §AP-6.1). Never to be approved "
                "(§AP-6.3)."))
        elif kind == "supplier_blocked":
            story.update(problem="blocked", status="on_hold", reason=(
                f"{supplier['name']} is blocked: {supplier['status_reason']}"))
        elif kind == "rejected":
            story.update(decision="rejected", status=None,
                         decision_note=REJECTION_NOTES[self.random.randrange(len(REJECTION_NOTES))])
        story["proposed"] = proposal_for(story["status"] or "approved")
        story["checks"] = checks_for(story["problem"], story["reason"])
        story["citations"] = citations_for(story["problem"], story["checks"])
        if story["follow_ups"] and story["follow_ups"][-1]["kind"] == "status_change":
            story["final_status"], story["final_reason"] = "approved", story["follow_ups"][-1]["reason"]
        else:
            story["final_status"], story["final_reason"] = story["status"], story["reason"]
        return story

    def status_change(self, day: date, reason: str, analyst: str, not_before: datetime) -> dict:
        asked = max(self.generator.moment(day, earliest=(10, 0), latest=(16, 30)),
                    not_before + timedelta(minutes=self.random.randint(15, 70)))
        return {"kind": "status_change", "requested_by": analyst, "requested_at": asked,
                "decided_at": asked + timedelta(minutes=self.random.randint(20, 150)), "reason": reason,
                "agent_name": self.random.choice(["claude-code", "claude-code", None])}

    def goods_receipt(self, day: date, order: Order, grn: str, quantities: dict) -> dict:
        asked = self.generator.moment(day, earliest=(11, 0), latest=(15, 30))
        if day == date(2026, 12, 18):
            asked = asked.replace(hour=11)
        return {"kind": "goods_receipt", "requested_by": order.buyer, "requested_at": asked,
                "decided_at": asked + timedelta(minutes=self.random.randint(15, 90)), "grn_number": grn,
                "po_number": order.po_number, "received_date": day,
                "lines": [{"item_code": code, "quantity_received": str(quantity)} for code, quantity in quantities.items()]}


def write_stories(plan: Plan, build_invoice, suppliers: list[dict]) -> list[dict]:
    writer = StoryWriter(plan.generator, build_invoice, suppliers)
    return [writer.story(invoice_plan) for invoice_plan in plan.invoices]


def story_for_existing(entry: dict, generator: Generator) -> dict:
    """The invoices that were already in the demo company (and the test scenarios rely on): given the same
    kind of story, with an Analyst, a run of the agent and the Manager's decision."""
    invoice = entry["invoice"]
    day = next_working_day(date.fromisoformat(invoice["invoice_date"]) + timedelta(days=1))
    if entry["status"] == "duplicate":
        day = date(2026, 11, 20)
    writer = StoryWriter(generator, None, [])
    story = {"invoice": invoice, "analyst": generator.analyst(day), "run_id": writer.run_id(),
             "reading": writer.reading(len(invoice["lines"])), **writer.timing(day), "decision": "applied",
             "decision_note": "", "follow_ups": [], "problem": entry["problem"], "status": entry["status"],
             "reason": entry["reason"] or READY_REASON}
    story["proposed"] = proposal_for(entry["status"])
    story["checks"] = checks_for(entry["problem"], story["reason"])
    story["citations"] = citations_for(entry["problem"], story["checks"])
    story["final_status"], story["final_reason"] = entry["status"], story["reason"]
    return story
