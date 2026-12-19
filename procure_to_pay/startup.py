"""startup.py - what the system container does when it starts, in order.

  0. refuse to start without the two program keys (PROCURE_TO_PAY_MCP_KEY, PROCURE_TO_PAY_PAGE_KEY)
  1. upgrade the database to the newest version (Alembic migrations)
  2. load the demo company data (only the first time: the database is empty)
  3. index the company documents (PDFs) for search - only new or changed files
  4. start the web server on port 8000

Every step is safe to repeat, so restarting the container never duplicates anything.
Run it with:  python -m procure_to_pay.startup
"""

import logging

import uvicorn
from alembic import command
from alembic.config import Config

from procure_to_pay.documents.document_ingestion import ingest_all_documents
from procure_to_pay.seed_data.load_seed_data import load_everything
from procure_to_pay.settings import PROJECT_ROOT, get_settings, require_keys

logger = logging.getLogger("procure_to_pay.startup")


def upgrade_database_to_latest_version() -> None:
    alembic_configuration = Config(str(PROJECT_ROOT / "alembic.ini"))
    command.upgrade(alembic_configuration, "head")
    logger.info("database is at the latest version")


def prepare_everything() -> None:
    require_keys(get_settings())
    upgrade_database_to_latest_version()
    load_everything()
    ingest_all_documents()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    prepare_everything()
    uvicorn.run("procure_to_pay.main:create_application", factory=True, host="0.0.0.0", port=8000)


if __name__ == "__main__":
    main()
