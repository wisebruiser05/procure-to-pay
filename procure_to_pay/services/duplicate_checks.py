"""duplicate_checks.py - is this invoice already in the system, or already waiting for approval?
(ap-policy.pdf AP-6)

  AP-6.1  same supplier and same invoice number, or the very same file  -> duplicate
  AP-6.2  same supplier, same total and same invoice date               -> suspected duplicate

Both recorded invoices AND invoice-recording requests still waiting in the approvals queue are
searched, so the same invoice uploaded twice in a row is caught even before anyone approves the first.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import ChangeRequest, ChangeRequestStatus, ChangeRequestType, Invoice
from procure_to_pay.formatting import format_inr
from procure_to_pay.services.check_result import AP_POLICY, CheckResult, cite
from procure_to_pay.services.invoice_facts import InvoiceFacts, to_decimal


def _same_number(first: str | None, second: str | None) -> bool:
    def normalise(value: str | None) -> str:
        return "".join((value or "").upper().split())
    return bool(first) and normalise(first) == normalise(second)


def _reasons(candidate: dict, invoice: InvoiceFacts) -> list[str]:
    reasons = []
    if _same_number(candidate["invoice_number"], invoice.invoice_number):
        reasons.append("same supplier and invoice number")
    if invoice.file_sha256 and candidate.get("file_sha256") == invoice.file_sha256:
        reasons.append("identical file")
    if (candidate["invoice_date"] == invoice.invoice_date.isoformat()
            and to_decimal(candidate["total_amount"], "total") == invoice.total_amount):
        reasons.append("same supplier, total and invoice date")
    return reasons


def find_possible_duplicates(session: Session, invoice: InvoiceFacts) -> list[dict]:
    candidates = []
    stored = session.scalars(select(Invoice).where(Invoice.supplier_id == invoice.supplier_id)).all()
    for other in stored:
        if other.id == invoice.existing_invoice_id:
            continue
        candidates.append({"reference": f"invoice #{other.id}", "invoice_id": other.id,
                           "invoice_number": other.invoice_number, "invoice_date": other.invoice_date.isoformat(),
                           "total_amount": str(other.total_amount), "status": other.status,
                           "file_sha256": other.file_sha256})
    waiting = session.scalars(select(ChangeRequest).where(
        ChangeRequest.request_type == ChangeRequestType.RECORD_INVOICE,
        ChangeRequest.status == ChangeRequestStatus.PENDING)).all()
    for request in waiting:
        values = request.proposed_values.get("invoice", {})
        if request.id == invoice.change_request_id or values.get("supplier_id") != invoice.supplier_id:
            continue
        candidates.append({"reference": f"request #{request.id}", "change_request_id": request.id,
                           "invoice_number": values.get("invoice_number"),
                           "invoice_date": values.get("invoice_date"),
                           "total_amount": values.get("total_amount", "0"), "status": "waiting for approval",
                           "file_sha256": values.get("file_sha256")})
    matches = []
    for candidate in candidates:
        reasons = _reasons(candidate, invoice)
        if reasons:
            candidate.pop("file_sha256", None)
            matches.append({**candidate, "match_reasons": reasons})
    return matches


def check_duplicates(session: Session, invoice: InvoiceFacts) -> CheckResult:
    matches = find_possible_duplicates(session, invoice)
    citations = [cite(AP_POLICY, "AP-6.1"), cite(AP_POLICY, "AP-6.2"), cite(AP_POLICY, "AP-6.3")]
    if not matches:
        return CheckResult("duplicates", "Not a duplicate", True, "No matching invoice found", [], citations)
    problems = [f"looks like {match['reference']} ({match['invoice_number']}, {match['invoice_date']}, "
                f"{format_inr(to_decimal(match['total_amount'], 'total'))}, {match['status']}): "
                f"{', '.join(match['match_reasons'])}" for match in matches]
    return CheckResult("duplicates", "Duplicate", False, f"Duplicate of {matches[0]['reference']}", problems,
                       citations)
