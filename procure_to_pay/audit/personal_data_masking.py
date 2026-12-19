"""personal_data_masking.py - hide personal data before anything is written to the audit log.
(ap-policy.pdf §AP-9)

Three layers, applied to every audit event:
  1. By field name: any value stored under a known personal-data name (contact_phone, bank_account_number,
     password, ...) is masked, whatever it looks like.
  2. By known names: the names of people in the company data (staff and supplier contacts) are replaced
     wherever they appear in free text.
  3. By pattern: email addresses, phone numbers, long digit runs (bank accounts) and GSTINs in free text.

Masking keeps a small hint (initials of a name, last 4 digits of a number) so a reviewer can still tell
two records apart without seeing the data itself.
"""

import re
from functools import lru_cache

PERSONAL_DATA_FIELDS = {
    "contact_name", "contact_phone", "contact_email", "full_name", "email", "phone", "phone_number",
    "bank_account_number", "account_number", "called_by", "username", "pan",
}
SECRET_FIELDS = {"password", "new_password", "old_password", "temporary_password", "api_key", "key", "password_hash"}
NAME_FIELDS = {"contact_name", "full_name", "called_by", "username"}

EMAIL_PATTERN = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
GSTIN_PATTERN = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z]\b")
PHONE_PATTERN = re.compile(r"(?<![\w.])\+\d{1,3}[\s-]?\d{3,5}[\s-]?\d{3,5}(?:[\s-]?\d{1,5})?\b")
# 9 to 18 digits in a row (bank accounts, mobiles), but not part of an amount like 1234567890.50
LONG_DIGITS_PATTERN = re.compile(r"(?<!\d)(?<!\d\.)\d{9,18}(?!\d)(?!\.\d)")


def keep_last_four_digits(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    return f"****{digits[-4:]}" if len(digits) >= 4 else "****"


def initials(name: str) -> str:
    """'Kavya Menon' -> 'K*** M***'; 'neha.kulkarni' -> 'n***.k***'"""
    return re.sub(r"[A-Za-z]+", lambda word: f"{word.group(0)[0]}***", name)


@lru_cache(maxsize=1)
def known_personal_names() -> tuple[str, ...]:
    """Names of real-looking people in the company data, longest first (so 'Neha Kulkarni' is
    replaced before 'Neha' would be)."""
    from procure_to_pay.seed_data import company_data

    names = {user["full_name"] for user in company_data.USERS}
    names |= {user["username"] for user in company_data.USERS}
    names |= {supplier["contact_name"] for supplier in company_data.SUPPLIERS}
    names.add(company_data.PENDING_NEW_SUPPLIER["contact_name"])
    return tuple(sorted(names, key=len, reverse=True))


def mask_text(text: str) -> str:
    for name in known_personal_names():
        text = text.replace(name, initials(name))
    text = EMAIL_PATTERN.sub(lambda match: match.group(0)[0] + "***@***", text)
    text = GSTIN_PATTERN.sub(lambda match: f"GSTIN-****{match.group(0)[-3:]}", text)
    text = PHONE_PATTERN.sub(lambda match: keep_last_four_digits(match.group(0)), text)
    text = LONG_DIGITS_PATTERN.sub(lambda match: keep_last_four_digits(match.group(0)), text)
    return text


def mask_field(field_name: str, value):
    if value is None or value == "":
        return value
    if field_name in SECRET_FIELDS:
        return "[hidden]"
    text = str(value)
    if field_name in NAME_FIELDS:
        return initials(text)
    if "email" in field_name:
        return text[0] + "***@***"
    return keep_last_four_digits(text) if re.search(r"\d", text) else "****"


def mask(value):
    """A masked copy of any JSON-like value (dictionary, list, text, number)."""
    if isinstance(value, dict):
        return {key: (mask_field(key, item) if (key in PERSONAL_DATA_FIELDS or key in SECRET_FIELDS)
                      and not isinstance(item, (dict, list)) else mask(item))
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask(item) for item in value]
    if isinstance(value, str):
        return mask_text(value)
    return value
