"""routes_documents_account_and_audit.py - company documents, "who am I", and the audit log.

  /documents...      search the policies and contracts; every hit is cited "file §section"
  /me                whose key this is, their role, and what they may ask for and decide
  /audit-events      the audit log (masked), e.g. every call of one agent run
"""

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from procure_to_pay.audit import audit_log
from procure_to_pay.documents import document_search
from procure_to_pay.rest_api.api_authentication import api_caller, database_work
from procure_to_pay.rest_api.json_answers import answer
from procure_to_pay.services.access_control import DECIDERS, PERMISSION_TO_REQUEST, PERMISSIONS, Actor

router = APIRouter()


# ------------------------------------------------------------------------------------- documents

@router.get("/documents", tags=["documents"], summary="The policies and contracts that can be searched")
def list_documents(caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    return answer({"documents": document_search.list_documents(session, caller)})


@router.get("/documents/search", tags=["documents"],
            summary="Find the rules or clauses that answer a question, each with its citation")
def search_documents(question: str = Query(..., max_length=500, examples=["How far may the invoice price differ?"]),
                     file_name: str | None = Query(None, description="Only search this document"),
                     limit: int = Query(4, ge=1, le=8),
                     caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    hits = document_search.search_documents(session, caller, question, file_name, limit)
    return answer({"question": question, "results": hits,
                   "note": None if hits else "Nothing in the company documents matches this question closely."})


@router.get("/documents/{file_name}/sections/{section_id}", tags=["documents"],
            summary="The exact text of one section, e.g. ap-policy.pdf / AP-4.1, for quoting")
def get_document_section(file_name: str, section_id: str, caller: Actor = Depends(api_caller),
                         session: Session = Depends(database_work)):
    return answer(document_search.get_document_section(session, caller, file_name, section_id))


@router.get("/documents/{file_name}/file", tags=["documents"], summary="The PDF itself")
def download_document(file_name: str, caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    path = document_search.document_file_path(session, caller, file_name)
    return FileResponse(path, media_type="application/pdf", filename=path.name)


@router.get("/suppliers/{supplier_id}/contract-prices/{item_code}", tags=["documents"],
            summary="The agreed unit price of an item, quoted from the supplier's signed contract (§3.1)")
def get_contract_price(supplier_id: str, item_code: str, caller: Actor = Depends(api_caller),
                       session: Session = Depends(database_work)):
    return answer(document_search.get_contract_price(session, caller, supplier_id, item_code))


# ------------------------------------------------------------------------------------- who am I, audit log

@router.get("/me", tags=["account"], summary="Whose key this is, and what they may do")
def who_am_i(caller: Actor = Depends(api_caller)):
    return answer({
        "full_name": caller.full_name, "employee_code": caller.employee_code, "role": caller.role,
        "channel": caller.channel, "agent_name": caller.agent_name, "run_id": caller.run_id,
        "permissions": sorted(PERMISSIONS[caller.role]),
        "may_ask_for": sorted(kind for kind, permission in PERMISSION_TO_REQUEST.items()
                              if permission in PERMISSIONS[caller.role]),
        "may_decide_on_the_screens": sorted(kind for kind, roles in DECIDERS.items() if caller.role in roles),
        "may_approve_through_this_key": False,
    })


@router.get("/audit-events", tags=["audit log"], summary="The audit log, newest first (personal data masked)")
def audit_events(run_id: str | None = Query(None, description="Every event of one agent run"),
                 outcome: str | None = Query(None, description="success, refused or error"),
                 channel: str | None = Query(None, description="screen, api, mcp or agent"),
                 event_type: str | None = None, text: str | None = None,
                 limit: int | None = Query(None, ge=1), offset: int | None = Query(None, ge=0),
                 caller: Actor = Depends(api_caller), session: Session = Depends(database_work)):
    return answer(audit_log.search_events(session, caller, run_id=run_id, outcome=outcome, channel=channel,
                                          event_type=event_type, text=text, limit=limit, offset=offset))
