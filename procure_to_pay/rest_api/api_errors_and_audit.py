"""api_errors_and_audit.py - every REST API answer that is not a success, and the audit line of every call.

Errors always have the same shape, so programs (and the MCP server) can pass them on to people:

    {"error": "<a sentence a person can read>", "kind": "<one word>"}

    401 not_signed_in   no API key, or one that is unknown, revoked or of a deactivated person
    403 refused         the key's owner may not do this (role, maker-checker, approvals are people-only)
    404 not_found       no such supplier, invoice, request, document ...
    422 rule_failed     a business rule says no (e.g. goods received would exceed the order)
    422 invalid_input   the call itself is malformed (missing field, wrong type)
    429 paused          too many wrong passwords for this username (agent app sign-in)
    500 system_error    something unexpected; logged with a reference, never a raw traceback

Every call to /api/v1 - allowed, refused or failed - is written to the audit log (masked): who,
through which channel and agent run, which endpoint, and the outcome.
"""

import logging
import secrets

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from procure_to_pay.audit import audit_log
from procure_to_pay.rest_api.api_authentication import MissingOrInvalidKey
from procure_to_pay.services.errors import BusinessRuleError, NotAllowed, NotFound
from procure_to_pay.services.sign_in_pause import PausedSignIn

logger = logging.getLogger("procure_to_pay.rest_api")
API_PREFIX = "/api/v1"
AGENT_STEPS = API_PREFIX + "/agent-steps"


def error_answer(request: Request, status_code: int, kind: str, message: str):
    """JSON for programs; a friendly page for people on the screens."""
    request.state.error_message = message  # for the audit line
    screen_page = getattr(request.app.state, "screen_problem_page", None)
    if screen_page and not request.url.path.startswith("/api/"):
        return screen_page(request, status_code, kind, message)
    headers = {"WWW-Authenticate": "Bearer"} if status_code == 401 else None
    return JSONResponse({"error": message, "kind": kind}, status_code=status_code, headers=headers)


def readable_validation_problem(error: RequestValidationError) -> str:
    problems = []
    for problem in error.errors()[:5]:
        where = ".".join(str(part) for part in problem.get("loc", ()) if part not in ("body", "query", "path", "header"))
        problems.append(f"{where or 'request'}: {problem.get('msg', 'is not valid')}")
    return "The request is not valid - " + "; ".join(problems) + "."


def install_error_answers(application: FastAPI) -> None:
    @application.exception_handler(MissingOrInvalidKey)
    async def not_signed_in(request: Request, problem: MissingOrInvalidKey):
        return error_answer(request, 401, "not_signed_in", str(problem))

    @application.exception_handler(PausedSignIn)
    async def paused(request: Request, problem: PausedSignIn):
        return error_answer(request, 429, "paused", str(problem))

    @application.exception_handler(NotAllowed)
    async def refused(request: Request, problem: NotAllowed):
        return error_answer(request, 403, "refused", str(problem))

    @application.exception_handler(NotFound)
    async def not_found(request: Request, problem: NotFound):
        return error_answer(request, 404, "not_found", str(problem))

    @application.exception_handler(BusinessRuleError)
    async def rule_failed(request: Request, problem: BusinessRuleError):
        return error_answer(request, 422, "rule_failed", str(problem))

    @application.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, problem: RequestValidationError):
        return error_answer(request, 422, "invalid_input", readable_validation_problem(problem))


def outcome_of(status_code: int) -> str:
    if status_code < 400:
        return "success"
    return "refused" if status_code in (401, 403) else "error"


def install_call_audit(application: FastAPI) -> None:
    @application.middleware("http")
    async def audit_every_api_call(request: Request, call_next):
        if not request.url.path.startswith(API_PREFIX):
            return await call_next(request)
        try:
            response = await call_next(request)
        except Exception:  # unexpected: answer politely, keep the details in the server log
            reference = secrets.token_hex(4)
            logger.exception("REST API failure %s on %s %s", reference, request.method, request.url.path)
            request.state.error_message = f"unexpected failure, reference {reference}"
            response = JSONResponse({"error": "Something went wrong inside the system. It has been logged "
                                              f"(reference {reference}); please try again or tell the Admin.",
                                     "kind": "system_error"}, status_code=500)
        if request.url.path == AGENT_STEPS and response.status_code == 201:
            return response  # the step itself is the audit line; a second 'api_call' line would double the story
        route = request.scope.get("route")
        endpoint = route.path if route else request.url.path
        if not endpoint.startswith(API_PREFIX):  # routes may keep their prefix separately
            endpoint = API_PREFIX + endpoint
        details = {"status_code": response.status_code,
                   "query": dict(request.query_params) or None,
                   "problem": getattr(request.state, "error_message", None)}
        await run_in_threadpool(
            audit_log.record_separately, getattr(request.state, "actor", None), "api_call",
            f"{request.method} {endpoint}"[:120],
            target_reference=" ".join(str(value) for value in request.path_params.values())[:60],
            details={key: value for key, value in details.items() if value is not None},
            outcome=outcome_of(response.status_code), channel=getattr(request.state, "channel", "api"))
        return response
