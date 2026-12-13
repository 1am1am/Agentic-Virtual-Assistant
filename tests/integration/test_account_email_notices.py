"""The change-email opt-out on the Account page, and its mention in the privacy policy."""

import pytest
from bs4 import BeautifulSoup
from fastapi import FastAPI
from sqlalchemy import select

from app.config import Settings
from app.core import timeutil
from app.models.platform import User

_EMAIL = "student@example.test"
_OTHER = "other@example.test"
_PASSWORD = "study group at 8 tomorrow"
_PATH = "/account/email-notices"


def _configure(app: FastAPI, *, since: str) -> None:
    app.state.settings = Settings(
        _env_file=None,
        secret_key=app.state.settings.secret_key,
        public_base_url="https://campusquest.example.test",
        auth_smtp_host="relay.example.test",
        auth_mail_from="campusquest@example.test",
        change_email_since=since,
    )


@pytest.fixture
def student(app, make_client, make_user, csrf_for):
    """A signed-in student with a second account beside it, change emails switched on."""
    _configure(app, since="2026-01-01T00:00:00+07:00")
    make_user(_EMAIL, _PASSWORD, email_verified_at=timeutil.now())
    make_user(_OTHER, _PASSWORD, email_verified_at=timeutil.now())
    client = make_client()
    client.post(
        "/login", data={"csrf_token": csrf_for(client), "email": _EMAIL, "password": _PASSWORD}
    )
    return client


def _box(client):
    page = BeautifulSoup(client.get("/account").text, "html.parser")
    return page.find("input", attrs={"name": "email_change_notices"})


def _stored(session_factory, email: str) -> bool:
    with session_factory() as db:
        return db.scalar(select(User.email_change_notices).where(User.email == email))


def test_the_choice_is_on_by_default_and_can_be_changed(student, csrf_for, session_factory) -> None:
    assert _box(student).has_attr("checked")
    off = student.post(_PATH, data={"csrf_token": csrf_for(student)})
    assert (off.status_code, off.headers["location"]) == (303, "/account?updated=1")
    assert _stored(session_factory, _EMAIL) is False and _stored(session_factory, _OTHER) is True
    assert not _box(student).has_attr("checked")
    student.post(_PATH, data={"csrf_token": csrf_for(student), "email_change_notices": "1"})
    assert _stored(session_factory, _EMAIL) is True


def test_saving_needs_a_csrf_token(student, session_factory) -> None:
    assert student.post(_PATH, data={}).status_code == 422
    assert _stored(session_factory, _EMAIL) is True


def test_an_anonymous_visitor_cannot_save(make_client, csrf_for) -> None:
    client = make_client()
    reply = client.post(_PATH, data={"csrf_token": csrf_for(client)})
    assert reply.status_code == 303 and reply.headers["location"].startswith("/login")


def test_the_choice_is_hidden_while_the_feature_is_off(app, student) -> None:
    _configure(app, since="")
    assert _box(student) is None


def test_the_privacy_policy_names_the_mail_and_the_opt_out(make_client) -> None:
    text = make_client().get("/privacy").text
    assert "Email thông báo" in text and 'href="/account"' in text
