"""scripts/seed_demo.py --base: accounts, password rules, orchestration (no database).

Owner: M1 | Layer: test
T1.12.3: the script refuses to run when APP_ENV=production.
The two profile.service calls and the user lookup are replaced, so nothing here opens a database.
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.errors import ValidationError
from app.core.security import email_error, normalize_email
from scripts import seed_demo


class FakeDb:
    """Just enough Session for seed_base: add and flush."""

    def __init__(self) -> None:
        self.added: list[object] = []

    def add(self, row: object) -> None:
        self.added.append(row)

    def flush(self) -> None:
        for row in self.added:
            if getattr(row, "id", None) is None:
                row.id = uuid4()  # type: ignore[attr-defined]


def _profile(monkeypatch: pytest.MonkeyPatch, *, with_complete: bool) -> list[object]:
    completed: list[object] = []
    fake = SimpleNamespace(get_current_term=lambda db: SimpleNamespace(code="2026-2027-HK1"))
    if with_complete:
        fake.complete_onboarding = lambda db, user_id: completed.append(user_id)
    monkeypatch.setattr(seed_demo, "profile_service", fake)
    return completed


def test_four_distinct_valid_accounts_and_only_sv1_is_onboarded() -> None:
    accounts = seed_demo.DEMO_ACCOUNTS
    assert [a.key for a in accounts] == ["sv1", "sv2", "sv3", "sv4"]
    assert len({a.email for a in accounts}) == 4
    for account in accounts:
        assert account.email == normalize_email(account.email)
        assert email_error(account.email) is None
    assert [a.key for a in accounts if a.onboarded] == ["sv1"]


@pytest.mark.parametrize(("length", "ok"), [(11, False), (12, True), (128, True), (129, False)])
def test_seed_password_length(length: int, ok: bool) -> None:
    assert (seed_demo.seed_password_error("x" * length) is None) is ok


def test_environment_password_wins_and_prompt_is_not_used() -> None:
    def prompt(_: str) -> str:
        raise AssertionError("prompt must not be called")

    env = {seed_demo.PASSWORD_ENV: "mat-khau-demo-1"}
    assert seed_demo.resolve_password(env, prompt) == "mat-khau-demo-1"


def test_empty_environment_variable_falls_back_to_the_prompt() -> None:
    answers = iter(["mat-khau-demo-1", "mat-khau-demo-1"])
    env = {seed_demo.PASSWORD_ENV: ""}
    assert seed_demo.resolve_password(env, lambda _: next(answers)) == "mat-khau-demo-1"


def test_prompt_is_asked_twice_and_must_match() -> None:
    answers = iter(["mat-khau-demo-1", "mat-khau-demo-1"])
    assert seed_demo.resolve_password({}, lambda _: next(answers)) == "mat-khau-demo-1"
    answers = iter(["mat-khau-demo-1", "mat-khau-demo-2"])
    with pytest.raises(ValidationError) as caught:
        seed_demo.resolve_password({}, lambda _: next(answers))
    assert "mat-khau" not in caught.value.message_vi


def test_weak_password_is_rejected_without_echoing_it() -> None:
    with pytest.raises(ValidationError) as caught:
        seed_demo.resolve_password({seed_demo.PASSWORD_ENV: "ngan"}, input)
    assert "ngan" not in caught.value.message_vi


def test_seed_base_creates_missing_accounts_and_onboards_sv1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    completed = _profile(monkeypatch, with_complete=True)
    monkeypatch.setattr(seed_demo, "_find_user", lambda db, email: None)
    db = FakeDb()
    report = seed_demo.seed_base(db, "mat-khau-demo-1")  # type: ignore[arg-type]
    assert report.created == ("sv1", "sv2", "sv3", "sv4") and report.existing == ()
    assert report.term_code == "2026-2027-HK1" and report.onboarding_pending is False
    assert len(completed) == 1
    hashes = [row.password_hash for row in db.added]  # type: ignore[attr-defined]
    assert all(h.startswith("$argon2") and "mat-khau" not in h for h in hashes)


def test_seed_base_is_idempotent_for_existing_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    _profile(monkeypatch, with_complete=True)
    monkeypatch.setattr(seed_demo, "_find_user", lambda db, email: SimpleNamespace(id=uuid4()))
    db = FakeDb()
    report = seed_demo.seed_base(db, "mat-khau-demo-1")  # type: ignore[arg-type]
    assert db.added == [] and report.created == ()
    assert report.existing == ("sv1", "sv2", "sv3", "sv4")


def test_seed_base_reports_pending_onboarding_when_m8_has_no_function(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _profile(monkeypatch, with_complete=False)
    monkeypatch.setattr(seed_demo, "_find_user", lambda db, email: None)
    report = seed_demo.seed_base(FakeDb(), "mat-khau-demo-1")  # type: ignore[arg-type]
    assert report.onboarding_pending is True


def test_no_option_is_a_usage_error() -> None:
    with pytest.raises(SystemExit) as caught:
        seed_demo.main([])
    assert caught.value.code == 2


@pytest.mark.parametrize("answer", ["", "reset", "yes", "RESET please"])
def test_reset_demo_without_the_exact_word_is_cancelled_and_touches_no_database(
    answer: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """--reset-demo asks to type RESET; anything else stops before opening a session (M3)."""
    assert seed_demo.main(["--reset-demo"], confirm=lambda _: answer) == 1
    assert "Đã huỷ" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv", [["--base"], ["--activities"], ["--reset-demo", "--yes"], ["--reset-demo"]]
)
def test_seed_refuses_in_production(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    """T1.12.3: no demo accounts (known password) and no demo reset on the production server."""
    monkeypatch.setenv("APP_ENV", "production")

    def boom(*_: object, **__: object) -> None:
        raise AssertionError("must refuse before any database or confirmation prompt")

    monkeypatch.setattr(seed_demo, "get_session_factory", boom)
    monkeypatch.setattr(seed_demo, "_run_reset", boom)
    monkeypatch.setattr(seed_demo, "_run_activities", boom)
    with pytest.raises(SystemExit) as exc:
        seed_demo.main(argv, environ={seed_demo.PASSWORD_ENV: "mat-khau-demo-1"}, confirm=boom)  # type: ignore[arg-type]
    assert exc.value.code == 2  # same code as the usage error
    err = capsys.readouterr().err
    assert "production" in err and "mat-khau" not in err


def test_seed_is_not_refused_in_demo(monkeypatch: pytest.MonkeyPatch) -> None:
    """The refusal is only for production: in demo the normal flow (here: cancel at RESET) runs."""
    monkeypatch.setenv("APP_ENV", "demo")
    assert seed_demo.main(["--reset-demo"], confirm=lambda _: "no") == 1
