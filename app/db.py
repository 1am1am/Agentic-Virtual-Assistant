"""SQLAlchemy engine and session factory.

Owner: M1 | Layer: L0 | Status: implemented (T1.1: engine and ping_db; T1.3: session factory)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import logging
from functools import lru_cache

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings

logger = logging.getLogger(__name__)

_CONNECT_TIMEOUT_SECONDS = 3


@lru_cache
def get_engine() -> Engine:
    """Return the process-wide engine. No connection is opened until first use."""
    return create_engine(
        get_settings().database_url,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"connect_timeout": _CONNECT_TIMEOUT_SECONDS},
    )


def ping_db() -> bool:
    """Return True if `SELECT 1` succeeds, False on any database error (never raises).

    Only the exception class is logged: the message may contain the connection URL.
    """
    try:
        with get_engine().connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logger.warning("database ping failed: %s", type(exc).__name__)
        return False
    return True


def session_factory_for(engine: Engine) -> sessionmaker[Session]:
    """Return a session factory bound to `engine` (no connection is opened here).

    `expire_on_commit=False`: after a commit, objects keep their loaded values, so code that
    reads an object right after the transaction (events, DTO conversion) never triggers a
    surprise query. `autoflush` stays on, so a query sees the session's own pending writes.
    The gateway (its own session, IO-47) and the tests use this with their own engines.
    """
    return sessionmaker(bind=engine, expire_on_commit=False)


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    """Return the process-wide session factory (T1.4's `get_db` and the jobs open sessions here)."""
    return session_factory_for(get_engine())
