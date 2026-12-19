"""change_requests.py - the approvals engine. Every change to the system's records goes through here.

  submit_request   Procurement or an Analyst ASKS for a change (through the MCP server, often via the agent).
                   It is checked and stored as PENDING. Nothing in the records changes yet.
  decide_request   a Manager on the agent page APPROVES (the change is checked again and made) or
                   REJECTS it (nothing is changed). Never the person who asked.
  list_requests    the approvals queue.

Nothing is ever deleted: a request ends as APPLIED or REJECTED, with who decided, when and why.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from procure_to_pay.audit import audit_log
from procure_to_pay.database.tables import ChangeRequest, ChangeRequestStatus, ChangeRequestType
from procure_to_pay.services import goods_receipts, invoices, purchase_orders, suppliers
from procure_to_pay.services.access_control import (
    Actor,
    Permission,
    require,
    require_can_decide,
    require_can_request,
)
from procure_to_pay.services.errors import BusinessRuleError, NotFound
from procure_to_pay.services.request_handling import as_json, paged_results
from procure_to_pay.services.suppliers import user_name

# For each kind of change: how to check it when asked, and how to make it when approved.
REQUEST_HANDLERS = {
    ChangeRequestType.CREATE_SUPPLIER: (suppliers.prepare_create_supplier, suppliers.apply_create_supplier),
    ChangeRequestType.UPDATE_SUPPLIER_STATUS: (suppliers.prepare_update_supplier_status,
                                               suppliers.apply_update_supplier_status),
    ChangeRequestType.CREATE_PURCHASE_ORDER: (purchase_orders.prepare_create_purchase_order,
                                              purchase_orders.apply_create_purchase_order),
    ChangeRequestType.UPDATE_PURCHASE_ORDER_STATUS: (purchase_orders.prepare_update_purchase_order_status,
                                                     purchase_orders.apply_update_purchase_order_status),
    ChangeRequestType.RECORD_GOODS_RECEIPT: (goods_receipts.prepare_record_goods_receipt,
                                             goods_receipts.apply_record_goods_receipt),
    ChangeRequestType.RECORD_INVOICE: (invoices.prepare_record_invoice, invoices.apply_record_invoice),
    ChangeRequestType.UPDATE_INVOICE_STATUS: (invoices.prepare_update_invoice_status,
                                              invoices.apply_update_invoice_status),
}
# Status changes must always say why.
REASON_REQUIRED = {ChangeRequestType.UPDATE_INVOICE_STATUS, ChangeRequestType.UPDATE_PURCHASE_ORDER_STATUS}


def request_details(session: Session, request: ChangeRequest) -> dict:
    return {
        "request_id": request.id, "request_type": request.request_type, "status": request.status,
        "summary": request.summary, "target_reference": request.target_reference,
        "proposed_values": request.proposed_values, "previous_values": request.previous_values,
        "reason": request.reason, "policy_citations": request.policy_citations,
        "requested_by": user_name(session, request.requested_by_user_id),
        "requested_via": request.requested_via_channel, "agent_name": request.agent_name, "run_id": request.run_id,
        "requested_at": request.requested_at, "decided_by": user_name(session, request.decided_by_user_id),
        "decided_at": request.decided_at, "decision_note": request.decision_note,
        "result_summary": request.result_summary, "can_be_decided_by": ["Manager"],
    }


def submit_request(session: Session, actor: Actor, request_type: str, values: dict, reason: str = "",
                   policy_citations: list[str] | None = None) -> ChangeRequest:
    with audit_log.audited_action(actor, f"request {request_type}"):
        require_can_request(actor, request_type)
        if not isinstance(values, dict):
            raise BusinessRuleError("The request details must be given as named values.")
        if request_type in REASON_REQUIRED and not (reason or "").strip():
            raise BusinessRuleError("Please say why this change is needed.")
        prepare, _ = REQUEST_HANDLERS[request_type]
        prepared = prepare(session, actor, values)
        citations = list(dict.fromkeys([*prepared.policy_citations, *(policy_citations or [])]))
        request = ChangeRequest(
            request_type=request_type, status=ChangeRequestStatus.PENDING, summary=prepared.summary,
            target_reference=prepared.target_reference, proposed_values=as_json(prepared.proposed_values),
            previous_values=as_json(prepared.previous_values), reason=(reason or "").strip(),
            policy_citations=citations, requested_by_user_id=actor.user_id, requested_via_channel=actor.channel,
            agent_name=actor.agent_name, run_id=actor.run_id)
        session.add(request)
        session.flush()
        audit_log.record(session, actor, "change_requested", f"request {request_type}",
                         target_reference=prepared.target_reference,
                         details={"request_id": request.id, "summary": prepared.summary, "reason": request.reason})
        return request


def existing_request(session: Session, request_id) -> ChangeRequest:
    try:
        request = session.get(ChangeRequest, int(request_id))
    except (TypeError, ValueError):
        request = None
    if request is None:
        raise NotFound(f"There is no request #{request_id}.")
    return request


def decide_request(session: Session, actor: Actor, request_id, approve: bool, note: str = "") -> ChangeRequest:
    """Approve (check again, then make the change) or reject (change nothing). Needs a Manager on the
    agent page who did not ask for the change."""
    request = existing_request(session, request_id)
    action = "approve request" if approve else "reject request"
    with audit_log.audited_action(actor, action, target_reference=request.target_reference,
                                  details={"request_id": request.id, "request_type": request.request_type}):
        require_can_decide(actor, request)
        if request.status != ChangeRequestStatus.PENDING:
            raise BusinessRuleError(f"Request #{request.id} was already {request.status}.")
        if not approve and not (note or "").strip():
            raise BusinessRuleError("Please say why the request is rejected, so the requester can fix it.")
        if approve:
            _, apply = REQUEST_HANDLERS[request.request_type]
            request.result_summary = apply(session, request, actor)
            request.status = ChangeRequestStatus.APPLIED
        else:
            request.status = ChangeRequestStatus.REJECTED
            request.result_summary = "Rejected: nothing was changed."
        request.decided_by_user_id = actor.user_id
        request.decided_at = datetime.now(timezone.utc)
        request.decision_note = (note or "").strip()
        audit_log.record(session, actor, "request_decided", action, target_reference=request.target_reference,
                         details={"request_id": request.id, "request_type": request.request_type,
                                  "result": request.result_summary, "note": request.decision_note,
                                  "requested_via": request.requested_via_channel, "agent_name": request.agent_name})
        return request


def list_requests(session: Session, actor: Actor, status: str | None = None, request_type: str | None = None,
                  waiting_for_me: bool = False, requested_by_me: bool = False, decided_within_days: int | None = None,
                  limit: int | None = None, offset: int | None = None) -> dict:
    require(actor, Permission.VIEW_RECORDS)
    query = select(ChangeRequest)
    if waiting_for_me:  # nothing waits for an Analyst: only a Manager decides
        query = query.where(ChangeRequest.status == ChangeRequestStatus.PENDING,
                            ChangeRequest.requested_by_user_id != actor.user_id,
                            ChangeRequest.request_type.in_(list(REQUEST_HANDLERS) if actor.role == "Manager" else []))
    if requested_by_me:
        query = query.where(ChangeRequest.requested_by_user_id == actor.user_id)
    if status:
        query = query.where(ChangeRequest.status == status)
    if request_type:
        query = query.where(ChangeRequest.request_type == request_type)
    if decided_within_days is not None:
        query = query.where(ChangeRequest.status != ChangeRequestStatus.PENDING,
                            ChangeRequest.decided_at >= datetime.now(timezone.utc) - timedelta(days=decided_within_days))
    return paged_results(session, query.order_by(ChangeRequest.requested_at.desc()),
                         lambda request: request_details(session, request), limit, offset)


def get_request(session: Session, actor: Actor, request_id) -> dict:
    require(actor, Permission.VIEW_RECORDS)
    return request_details(session, existing_request(session, request_id))
