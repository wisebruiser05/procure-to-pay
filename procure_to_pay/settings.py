"""settings.py - every setting of the Procure-to-Pay application in one place.

Values come from environment variables (or a local .env file), never from the code, so secrets
such as the two keys are never committed to git. Each setting has a safe default for a local demo,
except the two keys: without them the application refuses to start (see require_keys).
"""

from datetime import date, datetime, time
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

    # The two keys that say which program is calling (there are no passwords in the Level 3 version):
    #   mcp_key   the MCP server's key: may look things up and ASK for changes, never approve them
    #   page_key  the agent page's key: may also approve or reject (as a Manager), read the audit log
    #             and record agent steps
    # Make each with:  python -c "import secrets; print(secrets.token_urlsafe(32))"
    mcp_key: str = ""
    page_key: str = ""

    # The buyer company this system belongs to (fictional).
    company_name: str = "Acme Manufacturing Pvt Ltd"
    company_state_code: str = "27"  # Maharashtra: decides CGST+SGST (same state) or IGST (other state)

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
    return ProcureToPaySettings()


def require_keys(settings: ProcureToPaySettings) -> None:
    """The application does not start without both keys, or with the same key twice."""
    missing = [name for name, value in (("PROCURE_TO_PAY_MCP_KEY", settings.mcp_key),
                                        ("PROCURE_TO_PAY_PAGE_KEY", settings.page_key)) if len(value.strip()) < 16]
    if missing:
        raise RuntimeError(f"Set {' and '.join(missing)} in .env (at least 16 characters each). Make one with: "
                           'python -c "import secrets; print(secrets.token_urlsafe(32))"')
    if settings.mcp_key == settings.page_key:
        raise RuntimeError("PROCURE_TO_PAY_MCP_KEY and PROCURE_TO_PAY_PAGE_KEY must be different keys.")


def today() -> date:
    """The system's idea of today: the frozen demo date when one is set, otherwise the real date."""
    return get_settings().demo_today or datetime.now(INDIA).date()


def start_of_today() -> datetime:
    """Midnight at the start of today, Indian time."""
    return datetime.combine(today(), time.min, tzinfo=INDIA)
