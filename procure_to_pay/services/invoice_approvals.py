"""invoice_approvals.py - a Manager approves (or rejects) an invoice for payment.

  Only a Manager, signed in on the screens: never a program or an AI agent (ap-policy.pdf §AP-2.2, §AP-2.3).
  Only an invoice that is READY FOR APPROVAL (§AP-7.5), and only while it is still not a duplicate,
  passes GST and its supplier is not blocked: these are checked again at the moment of approval.
  Not the person who asked for the invoice to be recorded (maker-checker, §AP-2.4).
  Above INR 5,00,000 two DIFFERENT Managers must approve; it shows "approval 1 of 2" until then (§AP-7.6).
"""

from sqlalchemy.orm import Session

from procure_to_pay.audit import audit_log
from procure_to_pay.database.tables import ChangeRequest, InvoiceApproval, InvoiceStatus
from procure_to_pay.services.access_control import Actor, Permission, require, require_person_on_screen
from procure_to_pay.services.errors import BusinessRuleError, NotAllowed
from procure_to_pay.services.invoice_checks import run_invoice_checks
from procure_to_pay.services.invoice_facts import InvoiceFacts
from procure_to_pay.services.invoices import (
    approval_progress,
    approvals_needed,
    blocking_problems,
    existing_invoice,
    status_label,
)


def _check_may_decide(session: Session, actor: Actor, invoice) -> None:
    require_person_on_screen(actor, "Approving an invoice for payment")
    require(actor, Permission.APPROVE_INVOICES_FOR_PAYMENT)
    if invoice.status != InvoiceStatus.READY_FOR_APPROVAL:
        raise BusinessRuleError(f"Invoice {invoice.invoice_number} is {status_label(invoice.status)}; only an invoice "
                                "that is READY FOR APPROVAL can be approved or rejected (ap-policy.pdf §AP-7.5).")
    recording = session.get(ChangeRequest, invoice.recorded_from_request_id) if invoice.recorded_from_request_id else None
    if recording is not None and recording.requested_by_user_id == actor.user_id:
        raise NotAllowed("You asked for this invoice to be recorded, so another Manager must decide on paying it "
                         "(maker-checker, ap-policy.pdf §AP-2.4).")
    if any(approval.approver_user_id == actor.user_id for approval in invoice.approvals):
        raise NotAllowed(f"You already gave your approval on {invoice.invoice_number}; the second approval must come "
                         "from a different Manager (ap-policy.pdf §AP-7.6).")


def approve_invoice(session: Session, actor: Actor, invoice_id, note: str = "") -> dict:
    invoice = existing_invoice(session, invoice_id)
    with audit_log.audited_action(actor, "approve invoice", target_reference=invoice.invoice_number):
        _check_may_decide(session, actor, invoice)
        problems = blocking_problems(run_invoice_checks(session, InvoiceFacts.from_stored_invoice(invoice)))
        if problems:
            raise BusinessRuleError("It can no longer be approved: " + " | ".join(problems) +
                                    ". Ask an Analyst to change its status.")
        given = sum(1 for approval in invoice.approvals if approval.decision == "approved")
        step = given + 1
        session.add(InvoiceApproval(invoice_id=invoice.id, approver_user_id=actor.user_id, approval_step=step,
                                    decision="approved", note=(note or "").strip()))
        needed = approvals_needed(invoice)
        if step >= needed:
            invoice.status = InvoiceStatus.APPROVED
            invoice.status_reason = f"Approved for payment ({step} of {needed})."
        else:
            invoice.status_reason = f"Approval {step} of {needed} given; a second, different Manager must approve " \
                                    "(ap-policy.pdf §AP-7.6)."
        session.flush()
        session.refresh(invoice)
        audit_log.record(session, actor, "invoice_approved", "approve invoice", target_reference=invoice.invoice_number,
                         details={"invoice_id": invoice.id, "approval": f"{step} of {needed}",
                                  "total_amount": invoice.total_amount, "status": invoice.status})
        return {"invoice_id": invoice.id, "status": invoice.status, "approval": f"{step} of {needed}",
                "progress": approval_progress(session, invoice)}


def reject_invoice(session: Session, actor: Actor, invoice_id, note: str) -> dict:
    invoice = existing_invoice(session, invoice_id)
    with audit_log.audited_action(actor, "reject invoice", target_reference=invoice.invoice_number):
        _check_may_decide(session, actor, invoice)
        if not (note or "").strip():
            raise BusinessRuleError("Please say why the invoice is rejected.")
        session.add(InvoiceApproval(invoice_id=invoice.id, approver_user_id=actor.user_id,
                                    approval_step=len(invoice.approvals) + 1, decision="rejected", note=note.strip()))
        invoice.status = InvoiceStatus.REJECTED
        invoice.status_reason = f"Rejected by a Manager: {note.strip()}"
        session.flush()
        audit_log.record(session, actor, "invoice_rejected", "reject invoice", target_reference=invoice.invoice_number,
                         details={"invoice_id": invoice.id, "note": note.strip()})
        return {"invoice_id": invoice.id, "status": invoice.status}
