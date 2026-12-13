"""Change emails against real PostgreSQL: the queries, the row lock and the recipient rule."""

import uuid
from datetime import timedelta

from sqlalchemy import Engine, insert, select, update
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.core import timeutil
from app.core.account_mail import SendOutcome
from app.models.notifications import Notification
from app.models.platform import User
from app.modules.notifications import mail


def test_two_changes_make_one_email_and_are_not_sent_again(
    pg_models_engine: Engine, seed, monkeypatch
) -> None:
    now = timeutil.now()
    user_id = seed.user("student@example.test")
    activity_id = seed.activity()
    delivered = now - timedelta(minutes=20)
    with pg_models_engine.begin() as connection:
        connection.execute(update(User).where(User.id == user_id).values(email_verified_at=now))
        for _ in range(2):
            connection.execute(
                insert(Notification).values(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    activity_id=activity_id,
                    type="activity_changed",
                    title_vi="Đổi giờ",
                    message_vi="Giờ mới",
                    payload={},
                    due_at=delivered,
                    delivered_at=delivered,
                    dedupe_key=str(uuid.uuid4()),
                )
            )
    sent: list[str] = []

    def fake_send(_settings, address: str, _subject: str, _body: str) -> SendOutcome:
        sent.append(address)
        return SendOutcome.SENT

    monkeypatch.setattr(mail, "send_mail", fake_send)
    settings = Settings(_env_file=None, change_email_since=(now - timedelta(hours=1)).isoformat())

    def run() -> int:
        return mail.send_due(
            sessionmaker(pg_models_engine),
            now,
            settings=settings,
            limits=mail.load_limits(),
            still_planned=lambda _db, _user, _activity: True,
        )

    assert (run(), run()) == (1, 0)
    assert sent == ["student@example.test"]


def test_a_change_that_was_undone_is_closed_without_mail(
    pg_models_engine: Engine, seed, monkeypatch
) -> None:
    now = timeutil.now()
    user_id = seed.user("student@example.test")
    activity_id = seed.activity()
    delivered = now - timedelta(minutes=20)

    def start(old_hour: int, new_hour: int) -> dict:
        def moment(hour: int) -> dict:
            return {"start_at": f"2026-12-15T{hour:02d}:00:00+00:00", "start_has_time": True}

        return {"changes": [{"field": "start", "old": moment(old_hour), "new": moment(new_hour)}]}

    with pg_models_engine.begin() as connection:
        connection.execute(update(User).where(User.id == user_id).values(email_verified_at=now))
        for payload in (start(1, 2), start(2, 1)):
            connection.execute(
                insert(Notification).values(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    activity_id=activity_id,
                    type="activity_changed",
                    title_vi="Đổi giờ",
                    message_vi="Giờ mới",
                    payload=payload,
                    due_at=delivered,
                    delivered_at=delivered,
                    dedupe_key=str(uuid.uuid4()),
                )
            )
    sent: list[str] = []

    def fake_send(_settings, address: str, _subject: str, _body: str) -> SendOutcome:
        sent.append(address)
        return SendOutcome.SENT

    monkeypatch.setattr(mail, "send_mail", fake_send)
    settings = Settings(_env_file=None, change_email_since=(now - timedelta(hours=1)).isoformat())
    sent_count = mail.send_due(
        sessionmaker(pg_models_engine),
        now,
        settings=settings,
        limits=mail.load_limits(),
        still_planned=lambda _db, _user, _activity: True,
    )
    assert sent_count == 0 and sent == []
    with pg_models_engine.connect() as connection:
        rows = connection.execute(
            select(Notification.email_done_at, Notification.email_sent_at).where(
                Notification.user_id == user_id
            )
        ).all()
    assert len(rows) == 2
    assert all(done is not None and sent_at is None for done, sent_at in rows)
