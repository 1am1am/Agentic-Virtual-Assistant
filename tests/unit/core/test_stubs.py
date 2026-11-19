"""app.core.stubs.load_fixture: reads and validates tests/fixtures/contracts/<Model>/<name>.json."""

from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError as PydanticError

from app.contracts.common import CurrentUser, Interval
from app.core import stubs
from app.core.stubs import load_fixture


def test_the_real_sample_fixture_loads_and_validates() -> None:
    user = load_fixture(CurrentUser, "default")
    assert isinstance(user, CurrentUser)
    assert user.id == UUID("00000000-0000-4000-8000-000000000001")
    assert user.email == "student@example.com"
    assert user.display_name == "Sinh viên Mẫu"


def test_loaded_dto_is_frozen() -> None:
    user = load_fixture(CurrentUser, "default")
    with pytest.raises(PydanticError):
        user.email = "other@example.com"  # type: ignore[misc]


def test_fixture_root_points_at_the_repo_folder() -> None:
    assert stubs._FIXTURE_ROOT.is_dir()
    assert stubs._FIXTURE_ROOT.parts[-3:] == ("tests", "fixtures", "contracts")


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(stubs, "_FIXTURE_ROOT", tmp_path)
    return tmp_path


def _write(root: Path, model: str, name: str, text: str) -> None:
    folder = root / model
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.json").write_text(text, encoding="utf-8")


def test_folder_is_named_after_the_model_class(root: Path) -> None:
    _write(
        root,
        "Interval",
        "morning",
        '{"start": "2026-11-18T01:00:00Z", "end": "2026-11-18T02:00:00Z", "kind": "busy", "label": "Học"}',
    )
    interval = load_fixture(Interval, "morning")
    assert interval.kind == "busy"
    assert interval.label == "Học"
    assert interval.start.utcoffset().total_seconds() == 0


def test_missing_file_lists_available_cases(root: Path) -> None:
    _write(root, "CurrentUser", "alpha", "{}")
    _write(root, "CurrentUser", "beta", "{}")
    with pytest.raises(FileNotFoundError) as caught:
        load_fixture(CurrentUser, "gamma")
    message = str(caught.value)
    assert "gamma" in message
    assert "tests/fixtures/contracts/CurrentUser/gamma.json" in message
    assert "['alpha', 'beta']" in message


def test_missing_folder_reports_no_available_cases(root: Path) -> None:
    with pytest.raises(FileNotFoundError, match=r"available: \[\]"):
        load_fixture(CurrentUser, "default")


def test_invalid_json_raises_pydantic_error(root: Path) -> None:
    _write(root, "CurrentUser", "broken", "{not json")
    with pytest.raises(PydanticError):
        load_fixture(CurrentUser, "broken")


def test_wrong_shape_raises_pydantic_error(root: Path) -> None:
    _write(root, "CurrentUser", "wrong", '{"id": "not-a-uuid", "email": "a@example.com"}')
    with pytest.raises(PydanticError):
        load_fixture(CurrentUser, "wrong")


def test_unknown_field_is_rejected_because_contracts_forbid_extras(root: Path) -> None:
    _write(
        root,
        "CurrentUser",
        "extra",
        '{"id": "00000000-0000-4000-8000-000000000001", "email": "a@example.com",'
        ' "display_name": null, "password_hash": "x"}',
    )
    with pytest.raises(PydanticError):
        load_fixture(CurrentUser, "extra")


@pytest.mark.parametrize(
    "name",
    [
        "../default",
        "..",
        ".",
        "a/b",
        "a\\b",
        "/etc/passwd",
        "default.json",
        "",
        " default",
        "de fault",
        "default\n",
    ],
)
def test_unsafe_names_are_rejected(root: Path, name: str) -> None:
    with pytest.raises(ValueError, match="Invalid fixture name"):
        load_fixture(CurrentUser, name)


def test_a_file_outside_the_model_folder_is_never_read(root: Path) -> None:
    (root / "secret.json").write_text('{"id": "x"}', encoding="utf-8")
    with pytest.raises(ValueError):
        load_fixture(CurrentUser, "../secret")
