"""T1.15 acceptance through real forms, cookies and a disposable PostgreSQL database."""

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from bs4 import BeautifulSoup
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import AppEnv, Settings
from app.core import account_mail, timeutil
from app.core.accounts import auth_policy, digest, purge_expired_auth_state
from app.core.security import SESSION_COOKIE_NAME, decode_session, issue_session
from app.core.timeutil import frozen_clock
from app.models.platform import AuthChallenge, AuthRateLimit, AuthSession, User
from scripts.recover_admin import reset_admin

_EMAIL = "student@example.test"
_OTHER = "other@example.test"
_PASSWORD = "study group at 8 tomorrow"
_CHANGED = "different reading room passphrase"
_CODE_RE = re.compile(r"#([A-Za-z0-9_-]{43})\b")


@pytest.fixture
def outbox(
    app: FastAPI, session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> list[tuple[str, str]]:
    settings = app.state.settings
    app.state.settings = Settings(
        _env_file=None,
        secret_key=settings.secret_key,
        public_base_url="https://campusquest.example.test",
        auth_smtp_host="relay.example.test",
        auth_mail_from="campusquest@example.test",
    )
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(account_mail, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(
        account_mail,
        "deliver_account_message",
        lambda _settings, recipient, _subject, body: messages.append((recipient, body)),
    )
    return messages


def _code(messages: list[tuple[str, str]]) -> str:
    match = _CODE_RE.search(messages[-1][1])
    assert match is not None
    return match.group(1)


def _password_fields(password: str = _CHANGED) -> dict[str, str]:
    return {"password": password, "password_confirmation": password}


def _post(client: TestClient, csrf_for, path: str, **fields: str):
    return client.post(path, data={"csrf_token": csrf_for(client), **fields})


def _signin(client: TestClient, csrf_for, email: str = _EMAIL, password: str = _PASSWORD):
    return _post(client, csrf_for, "/login", email=email, password=password)


def test_signup_requires_mailbox_proof_and_keeps_role_server_side(
    outbox, make_client, csrf_for, session_factory
) -> None:
    client = make_client()
    assert 'name="password"' not in client.get("/register").text
    first = client.post(
        "/register",
        headers={"host": "untrusted.example.test"},
        data={"csrf_token": csrf_for(client), "email": _EMAIL.upper(), "password": _PASSWORD},
    )
    assert first.status_code == 200
    assert len(outbox) == 1 and outbox[0][0] == _EMAIL
    assert "https://campusquest.example.test/register/confirm#" in outbox[0][1]
    code = _code(outbox)
    assert _PASSWORD not in first.text and code not in first.text
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(User)) == 0
        assert db.scalar(select(AuthChallenge.digest)) == digest(code)
    assert client.get("/register/confirm").headers["referrer-policy"] == "no-referrer"
    result = _post(
        client,
        csrf_for,
        "/register/confirm",
        auth_code=code,
        display_name="Tên sinh viên",
        role="admin",
        **_password_fields(),
    )
    assert (result.status_code, result.headers["location"]) == (303, "/login?registered=1")
    assert client.get("/account").status_code == 303
    assert _signin(client, csrf_for, password=_CHANGED).status_code == 303
    assert "Tên sinh viên" in client.get("/account").text
    assert client.get("/admin").status_code == 403
    with session_factory() as db:
        user = db.scalar(select(User))
        assert user.role == "user" and user.email_verified_at is not None
        assert user.password_hash != _CHANGED
        assert db.scalar(select(func.count()).select_from(AuthChallenge)) == 0
    assert (
        _post(
            client, csrf_for, "/register/confirm", auth_code=code, **_password_fields()
        ).status_code
        == 422
    )


def test_mail_requests_use_uniform_public_responses(
    outbox, make_client, make_user, csrf_for
) -> None:
    make_user(_EMAIL, _PASSWORD, email_verified_at=timeutil.now())
    make_user("legacy@example.test", _PASSWORD)
    make_user("inactive@example.test", _PASSWORD, email_verified_at=timeutil.now(), is_active=False)
    make_user("admin@example.test", _PASSWORD, email_verified_at=timeutil.now(), role="admin")
    client = make_client()
    replies = [
        _post(client, csrf_for, "/forgot-password", email=address)
        for address in (
            _EMAIL,
            _OTHER,
            "legacy@example.test",
            "inactive@example.test",
            "admin@example.test",
        )
    ]
    assert {reply.status_code for reply in replies} == {200}
    assert len({reply.text for reply in replies}) == 1
    assert [address for address, _ in outbox] == [_EMAIL]
    duplicate = _post(client, csrf_for, "/register", email=_EMAIL)
    new = _post(client, csrf_for, "/register", email=_OTHER)
    assert duplicate.text == new.text
    assert [address for address, _ in outbox] == [_EMAIL, _OTHER]


def test_email_requests_need_csrf_and_cooldown_survives_app_restart(
    outbox, app, make_client, make_user, csrf_for, session_factory
) -> None:
    make_user(_EMAIL, _PASSWORD, email_verified_at=timeutil.now())
    client = make_client()
    csrf_for(client)
    assert client.post("/forgot-password", data={"email": _EMAIL}).status_code == 422
    assert outbox == []
    assert _post(client, csrf_for, "/forgot-password", email=_EMAIL).status_code == 200
    from app.main import create_app

    restarted = make_client(create_app(app.state.settings))
    assert _post(restarted, csrf_for, "/forgot-password", email=_EMAIL).status_code == 200
    assert len(outbox) == 1
    with session_factory() as db:
        assert _EMAIL not in " ".join(db.scalars(select(AuthRateLimit.bucket)))
    with frozen_clock(timeutil.now() + timedelta(seconds=auth_policy().email_cooldown_seconds + 1)):
        assert _post(restarted, csrf_for, "/forgot-password", email=_EMAIL).status_code == 200
    assert len(outbox) == 2


def test_reset_revokes_two_sessions_requires_new_login_and_rejects_reuse(
    outbox, make_client, make_user, csrf_for, session_factory
) -> None:
    user_id = make_user(_EMAIL, _PASSWORD, email_verified_at=timeutil.now())
    first, second, recovery = make_client(), make_client(), make_client()
    for client in (first, second):
        assert _signin(client, csrf_for).status_code == 303
        assert client.get("/account").status_code == 200
    _post(recovery, csrf_for, "/forgot-password", email=_EMAIL)
    code = _code(outbox)
    invalid = _post(
        recovery,
        csrf_for,
        "/reset-password",
        auth_code=code,
        password=_CHANGED,
        password_confirmation="different from the password",
    )
    assert invalid.status_code == 422 and code not in invalid.text and _CHANGED not in invalid.text
    reset = _post(recovery, csrf_for, "/reset-password", auth_code=code, **_password_fields())
    assert (reset.status_code, reset.headers["location"]) == (303, "/login?password_changed=1")
    assert len(outbox) == 2 and _CHANGED not in outbox[-1][1]
    assert all(client.get("/account").status_code == 303 for client in (first, second, recovery))
    with session_factory() as db:
        assert db.get(User, user_id).password_changed_at is not None
        assert db.scalar(select(func.count()).select_from(AuthSession)) == 0
    assert _signin(recovery, csrf_for).status_code == 422
    assert _signin(recovery, csrf_for, password=_CHANGED).status_code == 303
    assert (
        _post(
            recovery, csrf_for, "/reset-password", auth_code=code, **_password_fields()
        ).status_code
        == 422
    )


def test_expired_and_replaced_codes_are_rejected(outbox, make_client, make_user, csrf_for) -> None:
    make_user(_EMAIL, _PASSWORD, email_verified_at=timeutil.now())
    client = make_client()
    _post(client, csrf_for, "/forgot-password", email=_EMAIL)
    old = _code(outbox)
    current = timeutil.now()
    with frozen_clock(current + timedelta(minutes=2)):
        _post(client, csrf_for, "/forgot-password", email=_EMAIL)
        new = _code(outbox)
        assert new != old
        reply = _post(client, csrf_for, "/reset-password", auth_code=old, **_password_fields())
        assert reply.status_code == 422
    with frozen_clock(current + timedelta(minutes=20)):
        reply = _post(client, csrf_for, "/reset-password", auth_code=new, **_password_fields())
        assert reply.status_code == 422
        assert _signin(client, csrf_for).status_code == 303


def test_one_winner_when_a_reset_code_is_submitted_concurrently(
    outbox, make_client, make_user, csrf_for
) -> None:
    make_user(_EMAIL, _PASSWORD, email_verified_at=timeutil.now())
    _post(make_client(), csrf_for, "/forgot-password", email=_EMAIL)
    code = _code(outbox)
    barrier = threading.Barrier(2)

    def try_reset() -> int:
        client = make_client()
        csrf = csrf_for(client)
        barrier.wait(timeout=5)
        response = client.post(
            "/reset-password", data={"csrf_token": csrf, "auth_code": code, **_password_fields()}
        )
        return response.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = [executor.submit(try_reset), executor.submit(try_reset)]
        assert sorted(future.result(timeout=20) for future in outcomes) == [303, 422]
    assert len(outbox) == 2


def test_account_verification_is_bound_to_the_signed_in_user(
    outbox, make_user, make_client, csrf_for, session_factory
) -> None:
    user_id = make_user(_EMAIL, _PASSWORD)
    other_id = make_user(_OTHER, _PASSWORD)
    first, second = make_client(), make_client()
    assert _signin(first, csrf_for).status_code == 303
    assert _signin(second, csrf_for, email=_OTHER).status_code == 303
    assert _OTHER not in first.get("/account").text
    assert _post(first, csrf_for, "/account/email", email=_OTHER).status_code == 200
    assert outbox[-1][0] == _EMAIL
    code = _code(outbox)
    assert _post(second, csrf_for, "/account/verify-email", auth_code=code).status_code == 422
    assert _post(first, csrf_for, "/account/verify-email", auth_code=code).status_code == 303
    assert _post(first, csrf_for, "/account/verify-email", auth_code=code).status_code == 422
    with session_factory() as db:
        assert db.get(User, user_id).email_verified_at is not None
        assert db.get(User, other_id).email_verified_at is None


def test_self_service_cannot_edit_role_or_email_and_reauthenticates_for_password(
    make_user, make_client, csrf_for, session_factory
) -> None:
    user_id = make_user(_EMAIL, _PASSWORD)
    other_id = make_user(_OTHER, _PASSWORD)
    client = make_client()
    assert _signin(client, csrf_for).status_code == 303
    response = _post(
        client,
        csrf_for,
        "/account",
        email=_OTHER,
        role="admin",
        user_id=str(other_id),
        display_name="<b>tên hiển thị</b>",
    )
    assert response.status_code == 303
    page = client.get("/account")
    assert page.headers["cache-control"] == "no-store"
    invalid_name = "<b>" + "a" * 100
    invalid = _post(client, csrf_for, "/account", display_name=invalid_name)
    assert invalid.status_code == 422
    form = BeautifulSoup(invalid.text, "html.parser")
    field = form.select_one('input[name="display_name"]')
    assert field["value"] == invalid_name and field["aria-invalid"] == "true"
    assert form.select_one(f"#{field['aria-describedby']}")["role"] == "alert"
    assert "&lt;b&gt;tên hiển thị&lt;/b&gt;" in page.text and _OTHER not in page.text
    with session_factory() as db:
        assert db.get(User, user_id).role == "user" and db.get(User, user_id).email == _EMAIL
        assert db.get(User, other_id).display_name is None
    rejected = _post(
        client, csrf_for, "/account/password", current_password="wrong", **_password_fields()
    )
    assert rejected.status_code == 422 and client.get("/account").status_code == 200
    password_form = BeautifulSoup(rejected.text, "html.parser").select_one(
        'form[action="/account/password"]'
    )
    assert "Mật khẩu hiện tại không đúng." in password_form.select_one('[role="alert"]').text
    assert all(
        "value" not in field.attrs for field in password_form.select('input[type="password"]')
    )
    updated = _post(
        client, csrf_for, "/account/password", current_password=_PASSWORD, **_password_fields()
    )
    assert updated.status_code == 303 and client.get("/account").status_code == 303


def test_logout_revokes_server_session_and_roles_do_not_carry_over(
    app, make_user, make_client, csrf_for, session_factory
) -> None:
    user_id = make_user(_EMAIL, _PASSWORD)
    client = make_client()
    assert _signin(client, csrf_for).status_code == 303
    first_cookie = client.cookies.get(SESSION_COOKIE_NAME)
    session = decode_session(first_cookie, app.state.settings.secret_key)
    assert session is not None and session.handle is not None
    with session_factory() as db:
        assert db.get(AuthSession, digest(session.handle)).user_id == user_id
    assert _post(client, csrf_for, "/logout").status_code == 303
    client.cookies.set(SESSION_COOKIE_NAME, first_cookie)
    assert client.get("/account").status_code == 303
    client.cookies.clear()
    assert _signin(client, csrf_for).status_code == 303
    with session_factory.begin() as db:
        db.execute(update(User).where(User.id == user_id).values(role="admin"))
    assert client.get("/admin").status_code == 303
    assert _signin(client, csrf_for).status_code == 303
    assert client.get("/admin").status_code == 200


@pytest.mark.parametrize("expired", [False, True], ids=["revoked", "expired"])
def test_rejected_bell_request_returns_to_a_stable_login_page(
    app: FastAPI,
    make_user,
    make_client,
    csrf_for,
    session_factory: sessionmaker[Session],
    expired: bool,
) -> None:
    user_id = make_user(_EMAIL, _PASSWORD)
    client = make_client()
    assert _signin(client, csrf_for).status_code == 303
    assert 'hx-get="/partials/bell"' in client.get("/login").text

    with session_factory.begin() as db:
        sessions = AuthSession.user_id == user_id
        if expired:
            db.execute(
                update(AuthSession)
                .where(sessions)
                .values(expires_at=timeutil.now() - timedelta(seconds=1))
            )
        else:
            db.execute(delete(AuthSession).where(sessions))

    poll = client.get(
        "/partials/bell",
        headers={"HX-Request": "true", "HX-Current-URL": "http://testserver/activities"},
    )
    assert poll.status_code == 200
    assert poll.headers["HX-Redirect"] == "/login?next=%2Factivities"
    page = client.get(poll.headers["HX-Redirect"])
    assert page.status_code == 200
    shows_bell = 'hx-get="/partials/bell"' in page.text
    assert not shows_bell
    assert 'action="/logout"' not in page.text
    assert 'name="next" value="/activities"' in page.text

    guest = decode_session(client.cookies.get(SESSION_COOKIE_NAME), app.state.settings.secret_key)
    assert guest is not None and guest.user_id is None
    assert "set-cookie" not in client.get("/login").headers
    assert _signin(client, csrf_for).status_code == 303
    valid_poll = client.get("/partials/bell", headers={"HX-Request": "true"})
    assert valid_poll.status_code == 200
    assert "HX-Redirect" not in valid_poll.headers
    assert 'id="notification-bell"' in valid_poll.text


def test_old_signed_cookie_without_a_server_session_is_not_authorized(
    app, make_user, make_client
) -> None:
    from starlette.responses import Response

    user = make_user(_EMAIL, _PASSWORD)
    response = Response()
    issue_session(response, app.state.settings, user_id=user)
    guest = make_client()
    from http.cookies import SimpleCookie

    guest.cookies.set(
        SESSION_COOKIE_NAME, SimpleCookie(response.headers["set-cookie"])[SESSION_COOKIE_NAME].value
    )
    assert guest.get("/account").status_code == 303


def test_operator_reset_only_affects_active_admins(
    make_user, make_client, csrf_for, session_factory
) -> None:
    make_user(_EMAIL, _PASSWORD)
    admin = "admin@example.test"
    make_user(admin, _PASSWORD, role="admin")
    client = make_client()
    assert _signin(client, csrf_for, email=admin).status_code == 303
    with session_factory.begin() as db:
        assert not reset_admin(db, _EMAIL, _CHANGED, _CHANGED)
        assert reset_admin(db, admin, _CHANGED, _CHANGED)
    assert client.get("/admin").status_code == 303
    assert _signin(client, csrf_for, email=admin, password=_CHANGED).status_code == 303
    assert client.get("/admin").status_code == 200


def test_prod_registration_fails_closed_without_mail(
    app, make_client, csrf_for, session_factory
) -> None:
    app.state.settings = app.state.settings.model_copy(update={"app_env": AppEnv.PRODUCTION})
    client = make_client()
    assert '<form method="post" action="/register">' not in client.get("/register").text
    response = _post(client, csrf_for, "/register", email=_EMAIL, password=_PASSWORD)
    assert response.status_code == 503
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(User)) == 0


def test_login_budget_blocks_repeat_requests_and_recovers(make_client, csrf_for, make_user) -> None:
    make_user(_EMAIL, _PASSWORD)
    client = make_client()
    moment = timeutil.now()
    with frozen_clock(moment):
        for _ in range(auth_policy().requests_per_ip_per_minute):
            assert _signin(client, csrf_for, email=_OTHER).status_code == 422
        limited = _signin(client, csrf_for)
        assert limited.status_code == 429 and limited.headers["cache-control"] == "no-store"
    with frozen_clock(moment + timedelta(minutes=1, seconds=1)):
        assert _signin(client, csrf_for).status_code == 303


def test_admin_session_expires_before_the_signed_cookie(make_user, make_client, csrf_for) -> None:
    make_user(_EMAIL, _PASSWORD, role="admin")
    client = make_client()
    assert _signin(client, csrf_for).status_code == 303
    assert client.get("/admin").status_code == 200
    with frozen_clock(
        timeutil.now() + timedelta(hours=auth_policy().admin_session_hours, seconds=1)
    ):
        assert client.get("/admin").status_code == 303


def test_cleanup_is_bounded_by_expiry(
    outbox, make_client, make_user, csrf_for, session_factory, monkeypatch
) -> None:
    make_user(_EMAIL, _PASSWORD, email_verified_at=timeutil.now())
    _post(make_client(), csrf_for, "/forgot-password", email=_EMAIL)
    from app.core import accounts

    monkeypatch.setattr(accounts, "get_session_factory", lambda: session_factory)
    with frozen_clock(timeutil.now() + timedelta(minutes=31)):
        purge_expired_auth_state()
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(AuthChallenge)) == 0
        assert db.scalar(select(func.count()).select_from(AuthRateLimit)) == 0
