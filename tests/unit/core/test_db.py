"""ping_db returns False (and never raises) when the database is unreachable. No database needed."""

import pytest
from sqlalchemy import create_engine

from app.db import ping_db


def test_ping_db_false_when_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    # Port 1 on loopback: the connection is refused immediately.
    engine = create_engine(
        "postgresql+psycopg://u:p@127.0.0.1:1/d", connect_args={"connect_timeout": 1}
    )
    monkeypatch.setattr("app.db.get_engine", lambda: engine)
    assert ping_db() is False
