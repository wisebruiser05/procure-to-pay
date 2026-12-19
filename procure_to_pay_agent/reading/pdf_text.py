"""pdf_text.py - the text a digital PDF already carries (its "text layer"). A scanned PDF is only
pictures, so it has none and goes to the vision model instead."""

import io

from pypdf import PdfReader

LETTERS_PER_PAGE_FOR_TEXT = 40  # fewer than this on average: treat the PDF as a scan


def pdf_text_pages(content: bytes) -> list[str]:
    return [(page.extract_text() or "").strip() for page in PdfReader(io.BytesIO(content)).pages]


def has_text_layer(pages: list[str]) -> bool:
    return bool(pages) and sum(len(page) for page in pages) / len(pages) >= LETTERS_PER_PAGE_FOR_TEXT


def as_model_text(pages: list[str]) -> str:
    return "\n\n".join(f"--- page {number} of {len(pages)} ---\n{page}" for number, page in enumerate(pages, 1))
