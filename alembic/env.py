"""Alembic environment: imports app.models so autogenerate sees every table.

Owner: M1 | Layer: edge | Status: implemented (T1.3: metadata from app.models; reuses a connection passed by tests)
Composition root / edge code.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from logging.config import fileConfig

from sqlalchemy import Connection, engine_from_config, pool

from alembic import context
from app.config import get_settings
from app.models import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# `import app.models` (above) registers every table on Base.metadata (app/models/base.py).
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Emit SQL to stdout without connecting (`alembic upgrade head --sql`)."""
    context.configure(
        url=get_settings().database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_with(connection: Connection) -> None:
    """Configure Alembic on an open connection and run the migrations in one transaction."""
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run the migrations on a connection.

    Tests pass their own connection in `config.attributes["connection"]` (a throwaway database);
    otherwise connect with the URL from settings.
    """
    shared = config.attributes.get("connection")
    if shared is not None:
        _run_with(shared)
        return
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = get_settings().database_url
    connectable = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with connectable.connect() as connection:
        _run_with(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
