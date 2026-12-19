"""formatting.py - show numbers and dates the way people in India read them.

Indian grouping puts commas after the first three digits, then every two: 5,49,763.00 (5 lakh 49 thousand).
"""

from datetime import date, datetime
from decimal import Decimal

from procure_to_pay.settings import INDIA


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


def format_quantity(quantity: Decimal | int | None) -> str:
    if quantity is None:
        return "-"
    quantity = Decimal(str(quantity))
    if quantity == quantity.to_integral():
        return format_inr(quantity, with_symbol=False)[:-3]  # same grouping, no decimals
    return f"{quantity.normalize():f}"


def format_date(value: date | datetime | None) -> str:
    """19 Dec 2026"""
    if value is None:
        return "-"
    return f"{value.day} {value:%b %Y}"


def format_datetime(value: datetime | None) -> str:
    """19 Dec 2026, 09:14"""
    if value is None:
        return "-"
    if value.tzinfo is not None:  # stored in UTC; people read Indian time
        value = value.astimezone(INDIA)
    return f"{value.day} {value:%b %Y, %H:%M}"
