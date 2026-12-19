"""main.py - builds the Procure-to-Pay web application.

One application serves two kinds of visitors:
  - people, through the web screens (HTML pages)            -> procure_to_pay/web_screens/
  - programs, through the REST API under /api/v1 (JSON)       -> procure_to_pay/rest_api/
Both call the same business rules in procure_to_pay/services/, so a rule is written once and enforced everywhere.

Run it with:  uvicorn procure_to_pay.main:create_application --factory --port 8000
"""

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text

from procure_to_pay.database.connection import database_session
from procure_to_pay.rest_api import install_rest_api
from procure_to_pay.web_screens import install_web_screens


def create_application() -> FastAPI:
    application = FastAPI(
        title="Procure-to-Pay",
        description="Procure-to-Pay: the company system (synthetic data) behind the Procure-to-Pay agent.",
        version="0.6.0",
        docs_url="/api/docs",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url="/api/docs/oauth2-redirect",
        openapi_url="/api/openapi.json",
    )
    install_rest_api(application)
    install_web_screens(application)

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
