"""audit_log.py - the audit log: every look-up, request, decision, refusal and sign-in, masked.

Two ways to write an event:
  record(session, ...)              inside the current piece of work: if the work is undone (rolled
                                    back), its audit line is undone with it, so the log never claims
                                    a change that did not happen.
  record_separately(...)            in its own transaction, kept even when the work fails: used for
                                    refusals and errors, which must be logged precisely because the
                                    work did not go through.

audited_action() wraps a piece of work and writes the refusal or error line automatically.
Personal data is masked before anything is stored, and the database refuses to change, delete or
empty audit rows (triggers in migrations 0001 and 0002).
"""

import logging
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from procure_to_pay.audit.personal_data_masking import mask
from procure_to_pay.database.connection import database_session
from procure_to_pay.database.tables import AuditEvent, Channel
from procure_to_pay.services.access_control import Actor, Permission, require
from procure_to_pay.services.errors import BusinessRuleError, NotAllowed
from procure_to_pay.services.request_handling import as_json, paged_results

logger = logging.getLogger("procure_to_pay.audit")


def _event(actor: Actor | None, event_type: str, action: str, outcome: str, target_reference: str,
           details: dict | None, channel: str | None) -> AuditEvent:
    return AuditEvent(
        event_type=event_type, action=action, outcome=outcome,
        channel=channel or (actor.channel if actor else "screen"),
        actor_employee_code=actor.employee_code if actor else None,
        actor_role=actor.role if actor else None,
        agent_name=actor.agent_name if actor else None,
        run_id=actor.run_id if actor else None,
        target_reference=mask(target_reference or ""),
        details=mask(as_json(details or {})),
    )


def record(session: Session, actor: Actor | None, event_type: str, action: str, *, target_reference: str = "",
           details: dict | None = None, outcome: str = "success", channel: str | None = None) -> None:
    session.add(_event(actor, event_type, action, outcome, target_reference, details, channel))


MOST_STEP_DETAIL_CHARACTERS = 4000


def record_agent_step(session: Session, actor: Actor, agent: str, step: str, outcome: str, details: dict) -> None:
    """One step of an agent run, written by the agent app itself. Only agent app keys may do this, and every
    step must belong to a run, so that one run can be read as one story in the audit log."""
    if actor.channel != Channel.AGENT:
        raise NotAllowed("Only the agent app records agent steps.")
    if not actor.run_id:
        raise BusinessRuleError("Send the run this step belongs to in the X-Run-Id header.")
    if len(as_json(details)) > MOST_STEP_DETAIL_CHARACTERS:
        raise BusinessRuleError(f"A step's details may be at most {MOST_STEP_DETAIL_CHARACTERS} characters.")
    record(session, replace(actor, agent_name=agent), "agent_step", step[:120], details=details, outcome=outcome)


def record_separately(actor: Actor | None, event_type: str, action: str, *, target_reference: str = "",
                      details: dict | None = None, outcome: str = "success", channel: str | None = None) -> None:
    """Never raises: a broken audit write must not hide the real answer, but it is logged loudly."""
    try:
        with database_session() as session:
            session.add(_event(actor, event_type, action, outcome, target_reference, details, channel))
    except Exception:  # pragma: no cover - last-resort reporting
        logger.exception("AUDIT WRITE FAILED: %s %s", event_type, action)


@contextmanager
def audited_action(actor: Actor | None, action: str, target_reference: str = "", details: dict | None = None):
    """Run a piece of work; if it is refused or fails a business rule, write that to the audit log
    (in its own transaction) and pass the problem on unchanged."""
    try:
        yield
    except NotAllowed as refusal:
        record_separately(actor, "refusal", action, target_reference=target_reference, outcome="refused",
                          details={**(details or {}), "reason": str(refusal)})
        raise
    except BusinessRuleError as problem:
        record_separately(actor, "rule_failed", action, target_reference=target_reference, outcome="error",
                          details={**(details or {}), "reason": str(problem)})
        raise


def event_details(event: AuditEvent) -> dict:
    return {"event_id": event.id, "occurred_at": event.occurred_at, "event_type": event.event_type,
            "action": event.action, "outcome": event.outcome, "channel": event.channel,
            "actor_employee_code": event.actor_employee_code, "actor_role": event.actor_role,
            "agent_name": event.agent_name, "run_id": event.run_id, "target_reference": event.target_reference,
            "details": event.details}


def search_events(session: Session, actor: Actor, *, run_id: str | None = None, outcome: str | None = None,
                  channel: str | None = None, event_type: str | None = None, text: str | None = None,
                  since: datetime | None = None, limit: int | None = None, offset: int | None = None) -> dict:
    """The audit log, newest first, for anyone allowed to read it (every role; already masked)."""

    require(actor, Permission.VIEW_AUDIT_LOG)
    query = select(AuditEvent)
    for column, value in ((AuditEvent.run_id, run_id), (AuditEvent.outcome, outcome),
                          (AuditEvent.channel, channel), (AuditEvent.event_type, event_type)):
        if value:  # one value, or several separated by commas
            query = query.where(column.in_([part.strip() for part in value.split(",") if part.strip()]))
    if since:
        query = query.where(AuditEvent.occurred_at >= since)
    if text and text.strip():
        pattern = f"%{text.strip()}%"
        query = query.where(or_(AuditEvent.action.ilike(pattern), AuditEvent.target_reference.ilike(pattern),
                                AuditEvent.actor_employee_code.ilike(pattern)))
    return paged_results(session, query.order_by(AuditEvent.id.desc()), event_details, limit, offset)
