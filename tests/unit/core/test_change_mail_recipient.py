"""accounts.change_mail_address: who may receive an email about a changed activity."""

import uuid

import pytest
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session

from app.core import timeutil
from app.core.accounts import change_mail_address
from app.models.platform import User

_EMAIL = "student@example.test"


def _address(engine: Engine, user_id: uuid.UUID, **values: object) -> str | None:
    """Set the columns on the user, then ask for the change-mail address."""
    with Session(engine) as db:
        db.execute(update(User).where(User.id == user_id).values(**values))
        db.commit()
        return change_mail_address(db, user_id)


def test_a_verified_active_user_gets_mail_by_default(pg_models_engine: Engine, seed) -> None:
    user_id = seed.user(_EMAIL)
    assert _address(pg_models_engine, user_id, email_verified_at=timeutil.now()) == _EMAIL


@pytest.mark.parametrize(
    "blocker",
    [{"email_verified_at": None}, {"is_active": False}, {"email_change_notices": False}],
    ids=["unverified", "inactive", "opted-out"],
)
def test_each_condition_blocks_the_mail(pg_models_engine: Engine, seed, blocker: dict) -> None:
    user_id = seed.user(_EMAIL)
    values = {"email_verified_at": timeutil.now()} | blocker
    assert _address(pg_models_engine, user_id, **values) is None


def test_an_unknown_user_gets_no_mail(pg_models_engine: Engine) -> None:
    with Session(pg_models_engine) as db:
        assert change_mail_address(db, uuid.uuid4()) is None
