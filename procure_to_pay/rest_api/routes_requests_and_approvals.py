"""routes_requests_and_approvals.py - asking for changes, and why programs can never approve them.

  POST /requests                  ask for a change; it waits as PENDING until a person approves it
  GET  /requests, /requests/{id}  the approvals queue and one request

Programs ASK, people DECIDE. The approve/reject endpoints exist so that a program that tries gets a
clear, audited refusal instead of a mystery: approvals are made only by a person signed in on the
Procure-to-Pay screens (ap-policy.pdf §AP-2.3).
"""

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from procure_to_pay.database.tables import ChangeRequestStatus, ChangeRequestType
from procure_to_pay.rest_api.api_authentication import api_caller, database_work
from procure_to_pay.rest_api.json_answers import answer
from procure_to_pay.services import change_requests, invoice_approvals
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
             summary="Ask for a change (it waits for a person's approval on the screens)")
def submit_request(new_request: NewRequest, caller: Actor = Depends(api_caller),
                   session: Session = Depends(database_work)):
    request = change_requests.submit_request(session, caller, new_request.request_type, new_request.values,
                                             new_request.reason, new_request.policy_citations)
    session.commit()
    return answer({**change_requests.request_details(session, request),
                   "next_step": "Waiting for approval by a person signed in on the Procure-to-Pay screens."},
                  status_code=201)


@router.get("/requests", tags=["requests"], summary="List change requests (the approvals queue)")
def list_requests(status: ChangeRequestStatus | None = None, request_type: ChangeRequestType | None = None,
                  waiting_for_me: bool = Query(False, description="Pending requests the key's owner may decide"),
                  requested_by_me: bool = Query(False, description="Requests the key's owner made"),
                  limit: int | None = Query(None, ge=1), offset: int | None = Query(None, ge=0),
                  caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    return answer(change_requests.list_requests(session, caller, status, request_type, waiting_for_me,
                                                requested_by_me, limit, offset))


@router.get("/requests/{request_id}", tags=["requests"], summary="One change request and its decision")
def get_request(request_id: int, caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    return answer(change_requests.get_request(session, caller, request_id))


@router.post("/requests/{request_id}/approve", tags=["approvals (people only)"],
             summary="Always refused here: approvals are made by a person on the screens")
def approve_request(request_id: int, decision: Decision, caller: Actor = Depends(api_caller),
                    session: Session = Depends(database_work)):
    change_requests.decide_request(session, caller, request_id, approve=True, note=decision.note)  # refuses


@router.post("/requests/{request_id}/reject", tags=["approvals (people only)"],
             summary="Always refused here: rejections are made by a person on the screens")
def reject_request(request_id: int, decision: Decision, caller: Actor = Depends(api_caller),
                   session: Session = Depends(database_work)):
    change_requests.decide_request(session, caller, request_id, approve=False, note=decision.note)  # refuses


@router.post("/invoices/{invoice_id}/approve", tags=["approvals (people only)"],
             summary="Always refused here: only a Manager on the screens approves payment")
def approve_invoice(invoice_id: int, decision: Decision, caller: Actor = Depends(api_caller),
                    session: Session = Depends(database_work)):
    invoice_approvals.approve_invoice(session, caller, invoice_id, decision.note)  # refuses
