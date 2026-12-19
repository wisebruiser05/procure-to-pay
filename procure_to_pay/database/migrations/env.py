"""env.py - tells Alembic which database to change and what the tables should look like.

Alembic compares the classes in procure_to_pay/database/tables.py with the real database and writes or runs
"migrations": small, numbered scripts that create or change tables step by step, like a version
history for the database.
"""

from alembic import context
from sqlalchemy import create_engine

from procure_to_pay.database.tables import Base
from procure_to_pay.settings import get_settings

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Write the SQL to the screen instead of running it (alembic upgrade head --sql)."""
    context.configure(url=get_settings().database_url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Connect to the database and run the migrations inside one transaction."""
    engine = create_engine(get_settings().database_url)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
