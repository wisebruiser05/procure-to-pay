"""formatting.py - show rupee amounts the way people in India read them.

Indian grouping puts commas after the first three digits, then every two: 5,49,763.00 (5 lakh 49 thousand).
"""

from decimal import Decimal


def format_inr(amount: Decimal | int | float | None, with_symbol: bool = True) -> str:
    if amount is None:
        return "-"
    amount = Decimal(str(amount)).quantize(Decimal("0.01"))
    sign = "-" if amount < 0 else ""
    whole, paise = f"{abs(amount):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        pairs = []
        while len(head) > 2:
            pairs.insert(0, head[-2:])
            head = head[:-2]
        whole = ",".join([head, *pairs, tail]) if head else ",".join([*pairs, tail])
    return f"{sign}{'₹' if with_symbol else ''}{whole}.{paise}"
