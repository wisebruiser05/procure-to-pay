"""The REST API under /api/v1: how the two programs (the MCP server and the agent page) use the system.

Interactive documentation, with a "try it out" button: http://localhost:8000/api/docs
"""

from fastapi import APIRouter, FastAPI

from procure_to_pay.rest_api import (
    routes_cases,
    routes_chats,
    routes_documents_account_and_audit,
    routes_records,
    routes_requests_and_approvals,
    routes_sign_in,
)
from procure_to_pay.rest_api.api_errors_and_audit import API_PREFIX, install_call_audit, install_error_answers


def install_rest_api(application: FastAPI) -> None:
    api = APIRouter(prefix=API_PREFIX)
    for routes in (routes_records, routes_requests_and_approvals, routes_documents_account_and_audit,
                   routes_sign_in, routes_cases, routes_chats):
        api.include_router(routes.router)
    application.include_router(api)
    install_error_answers(application)
    install_call_audit(application)
