"""gstin_numbers.py - build and check Indian GST identification numbers (GSTIN).

A GSTIN has 15 characters, for example 27AAECA4321M1Z?:
  27          the state code (27 = Maharashtra)
  AAECA4321M  the business's PAN (income-tax number): 5 letters, 4 digits, 1 letter
  1           which registration of that PAN in that state (1 for the first)
  Z           always the letter Z
  ?           a check character computed from the first 14, so typing mistakes are caught

The demo data and documents use it, so every GSTIN in them is valid.
"""

import re
import string

CHARACTERS = string.digits + string.ascii_uppercase  # "0123456789ABC...Z": each character's value is its position

GSTIN_PATTERN = re.compile(r"^(\d{2})([A-Z]{5}\d{4}[A-Z])([1-9A-Z])Z([0-9A-Z])$")
PAN_PATTERN = re.compile(r"^[A-Z]{3}[ABCFGHJLPT][A-Z]\d{4}[A-Z]$")  # 4th letter = type of business

STATE_NAMES = {
    "06": "Haryana",
    "09": "Uttar Pradesh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "27": "Maharashtra",
    "29": "Karnataka",
    "33": "Tamil Nadu",
    "36": "Telangana",
}


def gstin_check_character(first_fourteen: str) -> str:
    """The official GSTIN check-character calculation (a weighted sum in base 36)."""
    total = 0
    for position, character in enumerate(first_fourteen):
        weighted = CHARACTERS.index(character) * (1 if position % 2 == 0 else 2)
        total += weighted // 36 + weighted % 36
    return CHARACTERS[(36 - total % 36) % 36]


def make_gstin(state_code: str, pan: str, registration_number: str = "1") -> str:
    first_fourteen = f"{state_code}{pan}{registration_number}Z"
    return first_fourteen + gstin_check_character(first_fourteen)


def gstin_problems(gstin: str) -> list[str]:
    """Everything wrong with a GSTIN, in plain words. An empty list means it is valid."""
    gstin = (gstin or "").strip().upper()
    if not gstin:
        return ["the GSTIN is missing"]
    match = GSTIN_PATTERN.match(gstin)
    if not match:
        return [f"'{gstin}' does not have the GSTIN format (2 digits, 10-character PAN, 1 character, Z, 1 character)"]
    problems = []
    state_code, pan = match.group(1), match.group(2)
    if state_code not in STATE_NAMES and not ("01" <= state_code <= "38"):
        problems.append(f"'{state_code}' is not an Indian state code")
    if not PAN_PATTERN.match(pan):
        problems.append(f"the PAN inside the GSTIN ('{pan}') is not a valid PAN")
    expected = gstin_check_character(gstin[:14])
    if gstin[14] != expected:
        problems.append(f"the check character is '{gstin[14]}' but should be '{expected}' (a typing mistake?)")
    return problems
