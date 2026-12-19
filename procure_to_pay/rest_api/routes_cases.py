"""routes_cases.py - the agent page's case views (page key only: a case includes its audit history).

  GET /cases               every invoice case, newest activity first; search, status, supplier, month
  GET /cases/{case_key}    one case: invoice-12 or request-7, with its readable, masked history
  GET /dashboard           the four figures for the person's role, the latest cases, this month by supplier
"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from procure_to_pay.rest_api.api_authentication import database_work, page_caller
from procure_to_pay.rest_api.json_answers import answer
from procure_to_pay.services import cases
from procure_to_pay.services.access_control import Actor

router = APIRouter()


@router.get("/cases", tags=["cases"], summary="Every invoice case, newest activity first (agent page only)")
def list_cases(text: str | None = Query(None, max_length=100), status: str | None = None,
               supplier_id: str | None = None, month: str | None = Query(None, description="YYYY-MM"),
               limit: int | None = None, offset: int | None = None,
               caller: Actor = Depends(page_caller), session: Session = Depends(database_work)):
    return answer(cases.list_cases(session, caller, text=text, status=status, supplier_id=supplier_id, month=month,
                                   limit=limit, offset=offset))


@router.get("/cases/{case_key}", tags=["cases"], summary="One case with its history (agent page only)")
def get_case(case_key: str, caller: Actor = Depends(page_caller), session: Session = Depends(database_work)):
    return answer(cases.get_case(session, caller, case_key))


@router.get("/dashboard", tags=["cases"], summary="The dashboard figures for the person's role (agent page only)")
def dashboard(caller: Actor = Depends(page_caller), session: Session = Depends(database_work)):
    return answer(cases.dashboard(session, caller))
