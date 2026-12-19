"""routes_requests_and_approvals.py - asking for changes, and deciding them.

  POST /requests                       Procurement or an Analyst asks for a change; it waits as PENDING
  GET  /requests, /requests/{id}       the approvals queue and one request
  POST /requests/{id}/approve|reject   a Manager decides, on the agent page (page key only)

Programs ASK, people DECIDE. With the MCP server's key, approve and reject are refused and the
refusal is written to the audit log (ap-policy.pdf §AP-2.3).
"""

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import ChangeRequestStatus, ChangeRequestType
from procure_to_pay.rest_api.api_authentication import api_caller, database_work, page_caller
from procure_to_pay.rest_api.json_answers import answer
from procure_to_pay.services import change_requests
from procure_to_pay.services.access_control import Actor

router = APIRouter()


class NewRequest(BaseModel):
    request_type: ChangeRequestType = Field(description="What kind of change")
    values: dict[str, Any] = Field(description="The details of the change; see the examples")
    reason: str = Field("", max_length=1000, description="Why the change is needed (required for some types)")
    policy_citations: list[str] = Field(default_factory=list, max_length=20,
                                        description='Rules relied on, e.g. "ap-policy.pdf §AP-4.1"')

    model_config = {"json_schema_extra": {"examples": [
        {"request_type": "record_invoice", "reason": "Matches PO-1001 and GRN-2001 exactly.",
         "policy_citations": ["ap-policy.pdf §AP-4.1"],
         "values": {"routing_status": "ready_for_approval",
                    "invoice": {"supplier_id": "SUP-001", "invoice_number": "BOS-INV-2041", "...": "..."}}},
        {"request_type": "record_goods_receipt", "reason": "Delivered to Stores - Pune today.",
         "values": {"po_number": "PO-1006", "lines": [{"item_code": "NUT-M8-100", "quantity_received": "20"}]}},
    ]}}


class Decision(BaseModel):
    note: str = Field("", max_length=1000)


@router.post("/requests", tags=["requests"], status_code=201,
             summary="Ask for a change (it waits for a Manager's approval on the agent page)")
def submit_request(new_request: NewRequest, caller: Actor = Depends(api_caller),
                   session: Session = Depends(database_work)):
    request = change_requests.submit_request(session, caller, new_request.request_type, new_request.values,
                                             new_request.reason, new_request.policy_citations)
    session.commit()
    return answer({**change_requests.request_details(session, request),
                   "next_step": "Waiting for a Manager's approval on the agent page (Approvals)."},
                  status_code=201)


@router.get("/requests", tags=["requests"], summary="List change requests (the approvals queue)")
def list_requests(status: ChangeRequestStatus | None = None, request_type: ChangeRequestType | None = None,
                  waiting_for_me: bool = Query(False, description="Pending requests the key's owner may decide"),
                  requested_by_me: bool = Query(False, description="Requests the key's owner made"),
                  limit: int | None = Query(None, ge=1), offset: int | None = Query(None, ge=0),
                  caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    return answer(change_requests.list_requests(session, caller, status=status, request_type=request_type,
                                                waiting_for_me=waiting_for_me, requested_by_me=requested_by_me,
                                                limit=limit, offset=offset))


@router.get("/requests/{request_id}", tags=["requests"], summary="One change request and its decision")
def get_request(request_id: int, caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    return answer(change_requests.get_request(session, caller, request_id))


def decided(session: Session, caller: Actor, request_id: int, approve: bool, note: str):
    request = change_requests.decide_request(session, caller, request_id, approve=approve, note=note)
    session.commit()
    return answer(change_requests.request_details(session, request))


@router.post("/requests/{request_id}/approve", tags=["approvals (agent page only)"],
             summary="A Manager approves: the change is checked again, then made (page key only)")
def approve_request(request_id: int, decision: Decision, caller: Actor = Depends(page_caller),
                    session: Session = Depends(database_work)):
    return decided(session, caller, request_id, True, decision.note)


@router.post("/requests/{request_id}/reject", tags=["approvals (agent page only)"],
             summary="A Manager rejects: nothing changes (page key only)")
def reject_request(request_id: int, decision: Decision, caller: Actor = Depends(page_caller),
                   session: Session = Depends(database_work)):
    return decided(session, caller, request_id, False, decision.note)
