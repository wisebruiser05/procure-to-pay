"""main.py - builds the Procure-to-Pay web application.

The Level 3 mock company system has no screens of its own: it is data, rules and a REST API under
/api/v1 (procure_to_pay/rest_api/), used by two programs only, each with its own key from .env:
  - the Procure-to-Pay MCP server (:8100), and so every AI agent: look-ups and requests
  - the agent page (:8200): what people see: log in, invoice cases with their history, Approvals

Run it with:  uvicorn procure_to_pay.main:create_application --factory --port 8000
"""

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text

from procure_to_pay.database.connection import database_session
from procure_to_pay.rest_api import install_rest_api
from procure_to_pay.settings import get_settings, require_keys


def create_application() -> FastAPI:
    require_keys(get_settings())
    application = FastAPI(
        title="Procure-to-Pay",
        description="Procure-to-Pay: the company system (synthetic data) behind the Procure-to-Pay agent.",
        version="1.0.0-level-3",
        docs_url="/api/docs",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url="/api/docs/oauth2-redirect",
        openapi_url="/api/openapi.json",
    )
    install_rest_api(application)

    @application.get("/", tags=["system"])
    def where_to_go() -> dict:
        """This system has no screens: people use the agent page."""
        return {"system": "Procure-to-Pay mock company system (synthetic data)",
                "people": "open the agent page: http://localhost:8200", "api": "/api/docs", "health": "/health"}

    @application.get("/health", tags=["system"])
    def health_check() -> JSONResponse:
        """Used by Docker to know the system is up: the web server answers and the database responds."""
        try:
            with database_session() as session:
                session.execute(text("SELECT 1"))
        except Exception as error:
            return JSONResponse({"status": "unhealthy", "database": f"unreachable ({type(error).__name__})"},
                                status_code=503)
        return JSONResponse({"status": "healthy", "database": "reachable"})

    return application
