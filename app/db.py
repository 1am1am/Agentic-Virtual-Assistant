"""SQLAlchemy engine and session factory.

Owner: M1 | Layer: L0 | Status: minimal (T1.1: engine and ping_db; T1.3/T1.4 add the session factory)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import logging
from functools import lru_cache

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings

logger = logging.getLogger(__name__)

_CONNECT_TIMEOUT_SECONDS = 3


@lru_cache
def get_engine() -> Engine:
    """Return the process-wide engine. No connection is opened until first use."""
    return create_engine(
        get_settings().database_url,
        pool_pre_ping=True,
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
