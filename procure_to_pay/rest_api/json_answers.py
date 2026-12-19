"""json_answers.py - turn the system's answers into JSON without losing a paisa.

Money and quantities are exact decimals in the system. Plain JSON would turn them into floating-point
numbers (1200.1 might come back as 1200.0999999), so they are sent as text: "1200.10".
Dates and times are sent in ISO format: "2026-12-19", "2026-12-19T10:30:00+05:30".
"""

from decimal import Decimal

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse


def answer(content, status_code: int = 200) -> JSONResponse:
    return JSONResponse(jsonable_encoder(content, custom_encoder={Decimal: str}), status_code=status_code)
