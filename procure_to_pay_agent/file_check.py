"""file_check.py - the supervisor's first step for an upload, before any AI sees anything.

Only PDF, JPEG and PNG are accepted, recognised by the file's first bytes (its "magic number"), never by
its name, so a program renamed to invoice.pdf is still refused. Anything else is refused WITHOUT being
opened. Limits: 10 MB and 10 pages.
"""

import io
from dataclasses import dataclass

from pypdf import PdfReader

from procure_to_pay_agent.problems import FileRefused

MOST_BYTES = 10 * 1024 * 1024
MOST_PAGES = 10
FILE_STARTS = {b"%PDF-": "pdf", b"\xff\xd8\xff": "jpeg", b"\x89PNG\r\n\x1a\n": "png"}


@dataclass(frozen=True)
class CheckedFile:
    file_name: str
    kind: str  # pdf, jpeg or png
    content: bytes
    pages: int


def check_upload(file_name: str, content: bytes) -> CheckedFile:
    name = (file_name or "the file").strip()[:120]
    if not content:
        raise FileRefused(f"'{name}' is empty.")
    if len(content) > MOST_BYTES:
        raise FileRefused(f"'{name}' is larger than {MOST_BYTES // (1024 * 1024)} MB.")
    kind = next((kind for start, kind in FILE_STARTS.items() if content.startswith(start)), None)
    if kind is None:
        raise FileRefused(f"Only PDF, JPEG and PNG invoices can be read; '{name}' is not one of them.")
    pages = 1
    if kind == "pdf":
        try:
            pages = len(PdfReader(io.BytesIO(content)).pages)
        except Exception:  # a damaged or fake PDF
            raise FileRefused(f"'{name}' could not be opened as a PDF.") from None
        if pages > MOST_PAGES:
            raise FileRefused(f"'{name}' has {pages} pages; invoices of at most {MOST_PAGES} pages can be read.")
    return CheckedFile(name, kind, content, pages)
