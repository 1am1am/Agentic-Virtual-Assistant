"""Pure tests for scripts/delete_user.py (T1.11): no database, no network, no real Google call.

Owner: M1 | Layer: test | Status: implemented (T1.11)
The orchestration (`main`) is tested with the database helpers replaced by recorders, so the order
of the three steps and every stop condition are checked here; the real SQL is in
test_delete_user_pg.py.
"""

from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.core.errors import ValidationError
from scripts import delete_user as du

EMAIL = "sinhvien@example.com"
SECRET = "refresh-token-abc123"
USER_ID = uuid4()


# --------------------------------------------------------------------------- helpers


class FakeSession:
    """Context-manager stand-in for a Session: records commits, touches nothing."""

    def __init__(self, log: list[str]) -> None:
        self.log = log

    def __enter__(self) -> "FakeSession":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def commit(self) -> None:
        self.log.append("commit")


def counts(connection: int = 0, evidence: int = 0) -> du.DeletionCounts:
    removed = {name: 0 for name, _ in du.OWNED_TABLES}
    removed["calendar_connections"] = connection
    removed["evidence"] = evidence
    delinked = {f"{name}.{col}": 0 for name, col in du.DELINKED_COLUMNS}
    delinked["activities.created_by"] = 2
    return du.DeletionCounts(removed=removed, delinked=delinked)


class CallLog(list[str]):
    """The shared call log; ``state`` holds what the fake database helpers return."""

    state: SimpleNamespace


@pytest.fixture
def log(monkeypatch: pytest.MonkeyPatch) -> CallLog:
    """Replace the database helpers with recorders; returns the shared call log."""
    calls = CallLog()
    state = SimpleNamespace(user=USER_ID, counts=counts(), keys=[], deleted=1)
    monkeypatch.setattr(du, "find_user_id", lambda db, email: state.user)
    monkeypatch.setattr(du, "count_rows", lambda db, user_id: state.counts)
    monkeypatch.setattr(du, "list_evidence_keys", lambda db, user_id: list(state.keys))

    def fake_delete(db: object, user_id: UUID) -> int:
        calls.append("delete")
        return state.deleted

    monkeypatch.setattr(du, "delete_user_row", fake_delete)
    calls.state = state
    return calls


def run(log: list[str], *argv: str, prompt=lambda _: EMAIL, calendar=None, tmp: Path | None = None):
    environ = {du.EVIDENCE_DIR_ENV: str(tmp)} if tmp else {}
    return du.main(
        [EMAIL, *argv],
        environ=environ,
        prompt=prompt,
        session_factory=lambda: FakeSession(log),
        calendar=calendar if calendar is not None else SimpleNamespace(),
    )


# --------------------------------------------------------------------------- parsing


def test_parser_reads_email_flags_and_evidence_dir() -> None:
    args = du.build_parser().parse_args([EMAIL, "--yes", "--evidence-dir", "x"])
    assert (args.email, args.yes, args.evidence_dir) == (EMAIL, True, "x")
    assert du.build_parser().parse_args([EMAIL]).yes is False


def test_missing_email_is_a_usage_error_with_exit_code_2() -> None:
    with pytest.raises(SystemExit) as exc:
        du.build_parser().parse_args([])
    assert exc.value.code == du.EXIT_USAGE


def test_blank_email_is_a_usage_error(log: CallLog, capsys: pytest.CaptureFixture[str]) -> None:
    code = du.main(["   "], environ={}, session_factory=lambda: FakeSession(log))
    assert code == du.EXIT_USAGE
    assert "email" in capsys.readouterr().err
    assert log == []


# --------------------------------------------------------------------------- confirmation


def test_confirmation_flag_skips_the_question() -> None:
    def never(_: str) -> str:
        raise AssertionError("must not ask")

    assert du.confirm_deletion(True, EMAIL, never) is True


@pytest.mark.parametrize("typed", [EMAIL, f"  {EMAIL.upper()} "])
def test_confirmation_accepts_the_same_email(typed: str) -> None:
    assert du.confirm_deletion(False, EMAIL, lambda _: typed) is True


def test_confirmation_rejects_another_email_and_end_of_input() -> None:
    assert du.confirm_deletion(False, EMAIL, lambda _: "khac@example.com") is False

    def eof(_: str) -> str:
        raise EOFError

    def interrupt(_: str) -> str:
        raise KeyboardInterrupt

    assert du.confirm_deletion(False, EMAIL, eof) is False
    assert du.confirm_deletion(False, EMAIL, interrupt) is False


def test_the_confirmation_prompt_does_not_contain_the_email() -> None:
    assert "@" not in du.PROMPT_VI


# --------------------------------------------------------------------------- evidence paths


def test_a_key_inside_the_root_resolves_inside_it(tmp_path: Path) -> None:
    path = du.resolve_evidence_path(tmp_path, "ab/cd.pdf")
    assert path == tmp_path.resolve() / "ab" / "cd.pdf"


@pytest.mark.parametrize(
    "key", ["", "   ", "../outside.pdf", "a/../../outside.pdf", "/etc/passwd", ".", "bad\x00key"]
)
def test_keys_that_are_empty_or_leave_the_root_are_rejected(tmp_path: Path, key: str) -> None:
    with pytest.raises(du.EvidenceFileError):
        du.resolve_evidence_path(tmp_path, key)


def test_a_symlink_that_points_outside_the_root_is_rejected(tmp_path: Path) -> None:
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    with pytest.raises(du.EvidenceFileError):
        du.resolve_evidence_path(root, "link/file.pdf")


# --------------------------------------------------------------------------- file removal


def test_files_are_removed_and_a_second_run_finds_them_gone(tmp_path: Path) -> None:
    (tmp_path / "a.pdf").write_bytes(b"x")
    (tmp_path / "b.png").write_bytes(b"y")
    first = du.remove_evidence_files(tmp_path, ["a.pdf", "b.png"])
    assert first == du.EvidenceResult(removed=2, missing=0)
    assert list(tmp_path.iterdir()) == []
    second = du.remove_evidence_files(tmp_path, ["a.pdf", "b.png"])
    assert second == du.EvidenceResult(removed=0, missing=2)


def test_a_repeated_key_is_handled_once(tmp_path: Path) -> None:
    (tmp_path / "a.pdf").write_bytes(b"x")
    result = du.remove_evidence_files(tmp_path, ["a.pdf", "a.pdf"])
    assert result == du.EvidenceResult(removed=1, missing=0)


def test_no_keys_and_no_directory_is_fine(tmp_path: Path) -> None:
    assert du.remove_evidence_files(tmp_path / "nope", []) == du.EvidenceResult(0, 0)
    assert du.remove_evidence_files(tmp_path / "nope", ["a.pdf"]) == du.EvidenceResult(0, 1)


def test_an_invalid_key_stops_the_run_before_any_file_is_removed(tmp_path: Path) -> None:
    (tmp_path / "a.pdf").write_bytes(b"x")
    with pytest.raises(du.EvidenceFileError):
        du.remove_evidence_files(tmp_path, ["a.pdf", "../outside.pdf"])
    assert (tmp_path / "a.pdf").exists()


def test_a_directory_is_never_removed(tmp_path: Path) -> None:
    (tmp_path / "folder").mkdir()
    with pytest.raises(du.EvidenceFileError):
        du.remove_evidence_files(tmp_path, ["folder"])
    assert (tmp_path / "folder").is_dir()


def test_an_os_error_is_reported_by_class_name_without_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "secret-name.pdf").write_bytes(b"x")

    def boom(self: Path, *args: object, **kwargs: object) -> None:
        raise PermissionError("denied: secret-name.pdf")

    monkeypatch.setattr(Path, "unlink", boom)
    with pytest.raises(du.EvidenceFileError) as exc:
        du.remove_evidence_files(tmp_path, ["secret-name.pdf"])
    assert "PermissionError" in str(exc.value)
    assert "secret-name" not in str(exc.value)


# --------------------------------------------------------------------------- revoke step


def test_revoke_calls_disconnect_of_the_calendar_service() -> None:
    seen: list[tuple[object, UUID]] = []
    calendar = SimpleNamespace(disconnect=lambda db, user_id: seen.append((db, user_id)))
    db = object()
    assert du.revoke_google_token(db, USER_ID, calendar=calendar) == du.RevokeOutcome.REQUESTED  # type: ignore[arg-type]
    assert seen == [(db, USER_ID)]


def test_revoke_warns_and_skips_when_disconnect_does_not_exist(
    capsys: pytest.CaptureFixture[str],
) -> None:
    outcome = du.revoke_google_token(object(), USER_ID, calendar=SimpleNamespace())  # type: ignore[arg-type]
    assert outcome == du.RevokeOutcome.SKIPPED_MISSING
    captured = capsys.readouterr()
    assert "disconnect" in captured.err and "CHƯA" in captured.err
    assert captured.out == ""


def test_the_real_skeleton_calendar_service_has_no_disconnect_yet_or_it_is_callable() -> None:
    """Guards the getattr: either M7 has not delivered it, or it is a callable."""
    assert callable(getattr(du.calendar_service, "disconnect", lambda: None))


# --------------------------------------------------------------------------- report text


def test_plan_and_report_hold_counts_only() -> None:
    result = counts(connection=1, evidence=2)
    text = "\n".join(
        du.plan_lines(result)
        + du.report_lines(result, du.RevokeOutcome.REQUESTED, du.EvidenceResult(2, 1))
    )
    assert "@" not in text
    assert "evidence: 2" in text and "activities.created_by: 2" in text
    assert "đã xóa 2" in text and "đã không còn trên đĩa 1" in text


@pytest.mark.parametrize("outcome", list(du.RevokeOutcome))
def test_every_revoke_outcome_has_a_report_line(outcome: du.RevokeOutcome) -> None:
    lines = du.report_lines(counts(), outcome, du.EvidenceResult(0, 0))
    assert lines[1].startswith("Google Calendar:")


# --------------------------------------------------------------------------- main: stop conditions


def test_unknown_email_exits_3_with_a_vietnamese_message_and_changes_nothing(
    log: CallLog, capsys: pytest.CaptureFixture[str]
) -> None:
    log.state.user = None
    assert run(log, "--yes") == du.EXIT_NOT_FOUND
    captured = capsys.readouterr()
    assert "Không tìm thấy tài khoản" in captured.err
    assert EMAIL not in captured.out + captured.err
    assert log == []


def test_a_cancelled_confirmation_exits_1_and_deletes_nothing(
    log: CallLog, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(log, prompt=lambda _: "khac@example.com") == du.EXIT_ERROR
    assert "Đã hủy" in capsys.readouterr().err
    assert "delete" not in log


def test_non_interactive_input_without_yes_cancels(log: CallLog) -> None:
    def eof(_: str) -> str:
        raise EOFError

    assert run(log, prompt=eof) == du.EXIT_ERROR
    assert "delete" not in log


def test_a_failing_disconnect_stops_before_files_and_delete_and_leaks_nothing(
    log: CallLog, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    log.state.counts = counts(connection=1, evidence=1)
    log.state.keys = ["a.pdf"]
    (tmp_path / "a.pdf").write_bytes(b"x")

    def failing(db: object, user_id: UUID) -> None:
        raise RuntimeError(f"google said {SECRET}")

    code = run(log, "--yes", calendar=SimpleNamespace(disconnect=failing), tmp=tmp_path)
    captured = capsys.readouterr()
    assert code == du.EXIT_ERROR
    assert "RuntimeError" in captured.err
    assert SECRET not in captured.out + captured.err
    assert "delete" not in log
    assert (tmp_path / "a.pdf").exists()


def test_an_app_error_from_disconnect_shows_its_vietnamese_message(
    log: CallLog, capsys: pytest.CaptureFixture[str]
) -> None:
    log.state.counts = counts(connection=1)

    def failing(db: object, user_id: UUID) -> None:
        raise ValidationError("Kết nối Google không hợp lệ.")

    assert run(log, "--yes", calendar=SimpleNamespace(disconnect=failing)) == du.EXIT_ERROR
    assert "Kết nối Google không hợp lệ." in capsys.readouterr().err
    assert "delete" not in log


def test_an_evidence_error_stops_before_the_delete(
    log: CallLog, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    log.state.keys = ["../outside.pdf"]
    assert run(log, "--yes", tmp=tmp_path) == du.EXIT_ERROR
    assert "Chưa xóa tài khoản" in capsys.readouterr().err
    assert "delete" not in log


def test_the_user_vanishing_before_the_delete_exits_3(log: CallLog) -> None:
    log.state.deleted = 0
    assert run(log, "--yes") == du.EXIT_NOT_FOUND


# --------------------------------------------------------------------------- main: happy paths


def test_without_a_connection_the_disconnect_is_not_called(
    log: CallLog, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    def must_not_run(db: object, user_id: UUID) -> None:
        raise AssertionError("no connection, no revoke")

    log.state.counts = counts(evidence=1)
    log.state.keys = ["a.pdf"]
    (tmp_path / "a.pdf").write_bytes(b"x")
    code = run(log, "--yes", calendar=SimpleNamespace(disconnect=must_not_run), tmp=tmp_path)
    out = capsys.readouterr().out
    assert code == du.EXIT_OK
    assert not (tmp_path / "a.pdf").exists()
    assert "Google Calendar: không có kết nối." in out
    assert "@" not in out and EMAIL not in out
    assert log == ["delete", "commit"]


def test_the_three_steps_run_in_order_and_the_token_is_never_printed(
    log: CallLog,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log.state.counts = counts(connection=1, evidence=1)
    log.state.keys = ["a.pdf"]
    (tmp_path / "a.pdf").write_bytes(b"x")

    def disconnect(db: object, user_id: UUID) -> None:
        log.append("revoke")
        assert (tmp_path / "a.pdf").exists()  # files are still there during step 1

    def keys_after_revoke(db: object, user_id: UUID) -> list[str]:
        assert "revoke" in log  # the keys are read after step 1
        return ["a.pdf"]

    monkeypatch.setattr(du, "list_evidence_keys", keys_after_revoke)
    code = run(log, "--yes", calendar=SimpleNamespace(disconnect=disconnect), tmp=tmp_path)
    captured = capsys.readouterr()
    assert code == du.EXIT_OK
    assert log == ["revoke", "commit", "delete", "commit"]
    assert not (tmp_path / "a.pdf").exists()
    assert "đã gửi yêu cầu thu hồi token" in captured.out
    assert SECRET not in captured.out + captured.err
    assert "@" not in captured.out


def test_a_missing_disconnect_warns_but_the_account_is_still_deleted(
    log: CallLog, capsys: pytest.CaptureFixture[str]
) -> None:
    log.state.counts = counts(connection=1)
    code = run(log, "--yes", calendar=SimpleNamespace())
    captured = capsys.readouterr()
    assert code == du.EXIT_OK
    assert "chưa có hàm disconnect" in captured.err
    assert "token CHƯA được thu hồi" in captured.out
    assert log == ["commit", "delete", "commit"]


def test_the_evidence_directory_comes_from_the_option_then_the_environment(
    log: CallLog, tmp_path: Path
) -> None:
    (tmp_path / "opt").mkdir()
    (tmp_path / "env").mkdir()
    (tmp_path / "opt" / "a.pdf").write_bytes(b"x")
    (tmp_path / "env" / "a.pdf").write_bytes(b"x")
    log.state.keys = ["a.pdf"]
    code = du.main(
        [EMAIL, "--yes", "--evidence-dir", str(tmp_path / "opt")],
        environ={du.EVIDENCE_DIR_ENV: str(tmp_path / "env")},
        session_factory=lambda: FakeSession(log),
        calendar=SimpleNamespace(),
    )
    assert code == du.EXIT_OK
    assert not (tmp_path / "opt" / "a.pdf").exists()
    assert (tmp_path / "env" / "a.pdf").exists()


def test_a_second_run_after_a_finished_deletion_is_safe(log: CallLog) -> None:
    assert run(log, "--yes") == du.EXIT_OK
    log.state.user = None
    assert run(log, "--yes") == du.EXIT_NOT_FOUND
