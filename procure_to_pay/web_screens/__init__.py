"""The web screens: what people see in the browser at http://localhost:8000.

Every page needs a signed-in person (except /sign-in). Pages only show and send what the person's
role allows; the same rules in procure_to_pay/services/ are checked again on every action.
"""

from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from procure_to_pay.settings import get_settings
from procure_to_pay.web_screens import (
    routes_admin,
    routes_dashboard_and_approvals,
    routes_documents_and_audit,
    routes_invoices,
    routes_purchasing,
    routes_sign_in_and_account,
    routes_suppliers,
)
from procure_to_pay.web_screens.page_rendering import go_to, render
from procure_to_pay.web_screens.signed_in_person import SESSION_COOKIE, SignInNeeded, safe_return_address

PROBLEM_HEADINGS = {401: "Please sign in", 403: "Not allowed", 404: "Not found", 422: "That did not work",
                    500: "Something went wrong"}
PAGE_SAFETY_HEADERS = {
    "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                               "script-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'self'",
}


def screen_problem_page(request: Request, status_code: int, kind: str, message: str):
    """A friendly page for a refusal, a missing record or a broken rule, instead of raw JSON."""
    actor = getattr(request.state, "actor", None)
    if actor is None:
        return go_to("/sign-in")
    referer = request.headers.get("referer", "")
    back = referer.split(str(request.base_url).rstrip("/"), 1)[-1] if referer.startswith(str(request.base_url)) else None
    hint = {403: "If you need this, ask a colleague with the right role, or the Admin.",
            404: "It may have been typed wrongly, or it does not exist yet (a request may still be waiting)."}
    return render(request, actor, "problem.html", status_code=status_code, heading=PROBLEM_HEADINGS.get(status_code,
                  "That did not work"), message=message, hint=hint.get(status_code), back_address=safe_return_address(back)
                  if back else None)


def install_web_screens(application: FastAPI) -> None:
    settings = get_settings()
    application.add_middleware(SessionMiddleware, secret_key=settings.session_secret_key,
                               session_cookie=SESSION_COOKIE, same_site="lax", https_only=False,
                               max_age=12 * 60 * 60)
    application.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    # Browsers ask for /favicon.ico on their own: answer with the Procure-to-Pay logo.
    application.add_api_route("/favicon.ico", lambda: FileResponse(Path(__file__).parent / "static" / "logo.svg",
                                                                    media_type="image/svg+xml"), include_in_schema=False)
    for routes in (routes_sign_in_and_account, routes_dashboard_and_approvals, routes_invoices, routes_suppliers,
                   routes_purchasing, routes_documents_and_audit, routes_admin):
        application.include_router(routes.router)
    application.state.screen_problem_page = screen_problem_page

    @application.exception_handler(SignInNeeded)
    async def go_and_sign_in(request: Request, needed: SignInNeeded):
        if needed.message:
            request.session["flash"] = [["info", needed.message]]
        return go_to(f"/sign-in?next={quote(safe_return_address(needed.return_to), safe='/')}")

    @application.middleware("http")
    async def page_safety_headers(request: Request, call_next):
        response = await call_next(request)
        if not request.url.path.startswith("/api/docs"):  # the API docs page loads its viewer from a CDN
            for name, value in PAGE_SAFETY_HEADERS.items():
                response.headers.setdefault(name, value)
        return response
