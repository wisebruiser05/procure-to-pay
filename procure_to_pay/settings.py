"""settings.py - every setting of the Procure-to-Pay application in one place.

Values come from environment variables (or a local .env file), never from the code, so secrets
such as the session key are never committed to git. Each setting has a safe default for a local
demo, except secrets, which are generated at start-up when they are not provided.
"""

import secrets
from datetime import date, datetime, time
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
INDIA = ZoneInfo("Asia/Kolkata")  # the company's time zone: dates and times are shown in Indian time


class ProcureToPaySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROCURE_TO_PAY_", env_file=".env", extra="ignore", env_ignore_empty=True)

    # Where the database lives. Inside Docker the host name is the database container, "database".
    database_url: str = "postgresql+psycopg://procure_to_pay:procure_to_pay@localhost:5433/procure_to_pay"

    # Signs the browser cookie that remembers who is signed in. Generated when not set, which only
    # means everyone has to sign in again after the system restarts.
    session_secret_key: str = ""
    # Signed-in sessions end after this many minutes without activity.
    session_timeout_minutes: int = 60

    # The password of the six demo people, set the first time the demo data is loaded. When empty, a
    # random one is made and printed once in the container log. Never written in the code.
    demo_user_password: str = ""

    # The buyer company this system belongs to (fictional).
    company_name: str = "Acme Manufacturing Pvt Ltd"
    company_state_code: str = "27"  # Maharashtra: decides CGST+SGST (same state) or IGST (other state)

    # Invoices above this total need two different Managers to approve them.
    high_value_invoice_threshold: Decimal = Decimal("500000.00")

    # Freeze "today" for a repeatable demo (e.g. 2026-12-19). Empty means the real date.
    demo_today: date | None = None

    # Company documents (policies and contracts) that the document search reads.
    company_documents_folder: Path = PROJECT_ROOT / "data" / "company_documents"
    embedding_model_name: str = "BAAI/bge-small-en-v1.5"
    embedding_cache_folder: Path | None = None  # where the model files are kept (set in the Docker image)

    # Largest page of results any list or API call returns.
    maximum_page_size: int = 50


@lru_cache(maxsize=1)
def get_settings() -> ProcureToPaySettings:
    settings = ProcureToPaySettings()
    if not settings.session_secret_key:
        settings.session_secret_key = secrets.token_urlsafe(32)
    return settings


def today() -> date:
    """The system's idea of today: the frozen demo date when one is set, otherwise the real date."""
    return get_settings().demo_today or datetime.now(INDIA).date()


def start_of_today() -> datetime:
    """Midnight at the start of today, Indian time."""
    return datetime.combine(today(), time.min, tzinfo=INDIA)
