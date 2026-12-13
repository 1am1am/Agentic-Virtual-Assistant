"""Change emails: when one is sent, combined, retried or dropped. SQLite, no real mail.

Owner: M4 | Status: implemented
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import JSON, MetaData, Table, create_engine, select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.core.account_mail import SendOutcome
from app.models.notifications import Notification
from app.modules.notifications import jobs, mail

NOW = datetime(2026, 12, 14, 5, 0, tzinfo=UTC)
ADDRESS = "student@example.test"


def _moment(hour_utc: int, key: str = "start_at") -> dict:
    """A stored `start` / `end` value, as the catalog writes it (UTC)."""
    value: dict = {key: f"2026-12-15T{hour_utc:02d}:00:00+00:00"}
    if key == "start_at":
        value["start_has_time"] = True
    return value


def _change(field: str, old: dict, new: dict) -> dict:
    return {"field": field, "old": old, "new": new}


def _start_payload(old_hour: int, new_hour: int) -> dict:
    return {"changes": [_change("start", _moment(old_hour), _moment(new_hour))]}


def _settings(**over: object) -> Settings:
    values = {
        "auth_smtp_host": "smtp.example.test",
        "auth_mail_from": "campusquest@example.test",
        "public_base_url": "https://campusquest.example.test",
        "change_email_since": "2026-12-01T00:00:00+07:00",
    }
    return Settings(_env_file=None, **(values | over))


class Harness:
    """An SQLite copy of `notifications`, a fake relay and fake eligibility answers."""

    def __init__(self, factory: sessionmaker) -> None:
        self.factory = factory
        self.sent: list[tuple[str, str, str]] = []
        self.outcome = SendOutcome.SENT
        self.address: str | None = ADDRESS
        self.planned = True
        self.limits = mail.load_limits()
        self.user = uuid4()
        self.activity = uuid4()

    def add(self, age_minutes: float = 20, **over: object) -> UUID:
        delivered = NOW - timedelta(minutes=age_minutes)
        values = {
            "id": uuid4(),
            "user_id": self.user,
            "activity_id": self.activity,
            "type": "activity_changed",
            "title_vi": "Đổi giờ",
            "message_vi": "Giờ mới: 08:00",
            "payload": {},
            "due_at": delivered,
            "delivered_at": delivered,
            "dedupe_key": str(uuid4()),
            "cancelled": False,
            "email_attempts": 0,
            "created_at": delivered,
        }
        with self.factory() as db:
            row = Notification(**(values | over))
            db.add(row)
            db.commit()
            return row.id

    def run(self, at: datetime = NOW, **settings: object) -> int:
        return mail.send_due(
            self.factory,
            at,
            settings=_settings(**settings),
            limits=self.limits,
            still_planned=lambda _db, _user, _activity: self.planned,
        )

    def row(self, row_id: UUID) -> Notification:
        with self.factory() as db:
            return db.scalars(select(Notification).where(Notification.id == row_id)).one()


@pytest.fixture
def box(monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    metadata = MetaData()
    columns = [col._copy() for col in Notification.__table__.columns]  # noqa: SLF001
    for col in columns:
        col.foreign_keys.clear()
        if col.name == "payload":
            col.type = JSON()
            col.server_default = None
    Table(Notification.__table__.name, metadata, *columns)
    monkeypatch.setattr(Notification.__table__.c.payload, "type", JSON())
    engine = create_engine("sqlite://")
    metadata.create_all(engine)
    harness = Harness(sessionmaker(engine, expire_on_commit=False))

    def fake_send(_settings, address: str, subject: str, body: str) -> SendOutcome:
        harness.sent.append((address, subject, body))
        return harness.outcome

    monkeypatch.setattr(mail, "send_mail", fake_send)
    monkeypatch.setattr(mail, "change_mail_address", lambda _db, _user: harness.address)
    yield harness
    engine.dispose()


def test_an_unread_change_is_mailed_once(box: Harness) -> None:
    row_id = box.add()
    assert box.run() == 1
    assert box.run(NOW + timedelta(minutes=1)) == 0
    ((address, subject, body),) = box.sent
    assert address == ADDRESS and subject == "[CampusQuest] Đổi giờ"
    assert f"/activities/{box.activity}" in body and "/account" in body
    row = box.row(row_id)
    assert row.email_sent_at is not None and row.email_done_at is not None


def test_it_waits_ten_minutes(box: Harness) -> None:
    box.add(age_minutes=9)
    assert box.run() == 0
    assert box.run(NOW + timedelta(minutes=1)) == 1


def test_pending_changes_of_one_activity_share_one_email(box: Harness) -> None:
    box.add(age_minutes=15, message_vi="Đổi địa điểm")
    box.add(age_minutes=1, message_vi="Đổi giờ lần nữa")
    assert box.run() == 1
    body = box.sent[0][2]
    assert body.index("Đổi địa điểm") < body.index("Đổi giờ lần nữa")


@pytest.mark.parametrize(
    "over",
    [
        {"read_at": NOW},
        {"delivered_at": NOW - timedelta(hours=25)},
        {"payload": {"activity_end_at": "2026-12-14T04:00:00Z"}},
    ],
    ids=["read", "too-old", "ended"],
)
def test_rows_that_must_not_be_mailed_are_closed(box: Harness, over: dict) -> None:
    row_id = box.add(**over)
    assert box.run() == 0 and box.sent == []
    row = box.row(row_id)
    assert row.email_done_at is not None and row.email_sent_at is None


def test_nothing_older_than_the_switch_on_is_mailed(box: Harness) -> None:
    box.add(age_minutes=60)
    assert box.run(change_email_since="2026-12-14T04:30:00+00:00") == 0
    assert box.sent == []


@pytest.mark.parametrize("why", ["dropped-plan", "no-address"])
def test_an_ineligible_recipient_is_closed(box: Harness, why: str) -> None:
    box.planned = why != "dropped-plan"
    box.address = None if why == "no-address" else ADDRESS
    row_id = box.add()
    assert box.run() == 0 and box.sent == []
    assert box.row(row_id).email_done_at is not None


def test_other_notification_types_are_left_alone(box: Harness) -> None:
    row_id = box.add(type="reminder_start")
    assert box.run() == 0
    assert box.row(row_id).email_done_at is None


def test_a_temporary_failure_is_retried_three_times_then_dropped(box: Harness) -> None:
    box.outcome = SendOutcome.TEMPORARY
    row_id = box.add()
    for minutes in (0, 1, 5, 10, 15):  # minute 1 is inside the 5-minute retry wait
        box.run(NOW + timedelta(minutes=minutes))
    assert len(box.sent) == 3
    row = box.row(row_id)
    assert row.email_attempts == 3 and row.email_done_at is not None and row.email_sent_at is None


def test_a_permanent_failure_is_not_retried(box: Harness) -> None:
    box.outcome = SendOutcome.PERMANENT
    box.add()
    box.run()
    box.run(NOW + timedelta(minutes=10))
    assert len(box.sent) == 1


def test_the_daily_cap_counts_emails_and_leaves_the_rest_open(box: Harness) -> None:
    box.limits = box.limits.model_copy(update={"daily_cap": 2})
    ids = []
    for _ in range(3):
        box.activity = uuid4()
        ids.append(box.add())
    assert box.run() == 2
    assert box.run(NOW + timedelta(minutes=1)) == 0
    assert [box.row(i).email_done_at is None for i in ids].count(True) == 1


def test_one_failing_email_does_not_stop_the_others(box: Harness, monkeypatch) -> None:
    def address(_db, user: UUID) -> str:
        if user == first:
            raise RuntimeError("boom")
        return ADDRESS

    first = box.user
    box.add(age_minutes=30)
    box.user = uuid4()
    box.add()
    monkeypatch.setattr(mail, "change_mail_address", address)
    assert box.run() == 1


def test_switched_off_touches_nothing(box: Harness) -> None:
    row_id = box.add(read_at=NOW)
    assert box.run(change_email_since="") == 0
    assert box.row(row_id).email_done_at is None


def test_the_job_is_off_without_the_switch_or_a_relay() -> None:
    assert jobs.enabled(_settings())
    assert not jobs.enabled(_settings(change_email_since=""))
    assert not jobs.enabled(_settings(auth_smtp_host="", auth_mail_from=""))


def test_logs_hold_no_address_or_text(box: Harness, caplog) -> None:
    box.add()
    with caplog.at_level("INFO"):
        box.run()
    assert ADDRESS not in caplog.text and "Đổi giờ" not in caplog.text


def test_a_change_that_was_undone_is_closed_without_mail(box: Harness) -> None:
    first = box.add(age_minutes=15, payload=_start_payload(1, 2))
    second = box.add(age_minutes=5, payload=_start_payload(2, 1))
    assert box.run() == 0 and box.sent == []
    for row_id in (first, second):
        row = box.row(row_id)
        assert row.email_done_at is not None and row.email_sent_at is None
        assert row.email_attempts == 0


def test_two_changes_of_one_field_make_one_line_from_first_old_to_last_new(box: Harness) -> None:
    box.add(age_minutes=15, payload=_start_payload(1, 2))
    box.add(age_minutes=5, payload=_start_payload(2, 3))
    assert box.run() == 1
    body = box.sent[0][2]
    assert body.count("đổi từ") == 1
    assert "đổi từ 08:00 15/12/2026 sang 10:00 15/12/2026" in body
    assert "09:00" not in body and ".." not in body


def test_a_reverted_field_is_dropped_but_the_other_change_is_mailed(box: Harness) -> None:
    box.add(
        age_minutes=15,
        payload={
            "changes": [
                _change("start", _moment(1), _moment(2)),
                _change("end", _moment(5, "end_at"), _moment(6, "end_at")),
            ]
        },
    )
    box.add(age_minutes=5, payload=_start_payload(2, 1))
    assert box.run() == 1
    body = box.sent[0][2]
    assert "Thời gian kết thúc: đổi từ 12:00 15/12/2026 sang 13:00 15/12/2026" in body
    assert "Thời gian bắt đầu" not in body


def test_a_cancellation_replaces_the_change_lines(box: Harness) -> None:
    box.add(age_minutes=15, payload=_start_payload(1, 2))
    box.add(
        age_minutes=5,
        title_vi="Hoạt động đã bị hủy: X",
        message_vi="Ban tổ chức đã hủy hoạt động này.",
        payload={"field": "status"},
    )
    assert box.run() == 1
    body = box.sent[0][2]
    assert "Ban tổ chức đã hủy hoạt động này." in body and "đổi từ" not in body


def test_a_row_with_an_unreadable_payload_is_still_mailed_with_its_own_text(box: Harness) -> None:
    box.add(message_vi="Nội dung cũ", payload={"unknown_key": 1})
    assert box.run() == 1
    assert "Nội dung cũ" in box.sent[0][2]


def test_a_group_that_cancelled_out_does_not_use_the_daily_cap(box: Harness) -> None:
    box.limits = box.limits.model_copy(update={"daily_cap": 1})
    box.add(age_minutes=30, payload=_start_payload(1, 2))
    box.add(age_minutes=29, payload=_start_payload(2, 1))
    box.activity = uuid4()
    box.add(age_minutes=20, payload=_start_payload(1, 2))
    assert box.run() == 1
    assert len(box.sent) == 1
