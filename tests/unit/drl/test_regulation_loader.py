import hashlib
import subprocess
import sys
import warnings
from pathlib import Path

import pytest
from pydantic import ValidationError
from yaml import YAMLError

from app.modules.drl.regulation_loader import read_regulation_file
from scripts import load_regulation

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE = REPO_ROOT / "data" / "regulation" / "TEST_fixture.yaml"


def test_read_test_regulation() -> None:
    regulation = read_regulation_file(FIXTURE)

    assert regulation.is_test_fixture
    assert regulation.term_scope == "semester"
    assert [category.name for category in regulation.categories] == [
        f"TEST Category {index}" for index in range(1, 6)
    ]
    assert sum(category.max_points for category in regulation.categories) == 100
    assert regulation.categories[2].aliases == ["tiêu chí 3", "mục 3"]
    assert regulation.rules[-1].points_min is None
    assert regulation.rules[-1].points_max is None


@pytest.mark.parametrize(
    ("original", "replacement", "error"),
    [
        ("code: C2, name:", "code: C1, name:", "Trùng mã nhóm tiêu chí"),
        ("code: C3.TEST2", "code: C2.TEST1", "Trùng mã quy tắc"),
        ("category: C2", "category: CX", "nhóm không tồn tại"),
        (
            "features_all: [test_attendance]",
            "features_all: [undeclared]",
            "chưa khai báo",
        ),
        (
            "competition_academic: [test_competition]",
            "competition_academic: [missing]",
            "chưa khai báo",
        ),
        ("points_min: 2", "points_min: 4", "Điểm tối thiểu vượt điểm tối đa"),
        ("points_max: 2", "points_max: .inf", "finite"),
        ("max_points: 20", "max_points: 0", "greater than 0"),
        ("max_points: 20", "max_points: 0.001", "tối đa hai chữ số thập phân"),
        ("max_points: 20", "max_points: 20.000000000000001", "tối đa hai chữ số thập phân"),
        ("max_points: 20", "max_points: 1000", "999.99"),
        ("points_min: 2", "points_min: 0.001", "tối đa hai chữ số thập phân"),
        ("points_max: 2", "points_max: 1000", "999.99"),
        ("per_term_cap: 6", "per_term_cap: 6.001", "tối đa hai chữ số thập phân"),
        ("citation: TEST mục 1", "citation: '  '", "Không được bỏ trống"),
        ("source_text: Hoạt động mẫu", "unknown_field: Hoạt động mẫu", "source_text"),
        ("roles_any: [participant]", "roles_any: [invalid_role]", "roles_any"),
        ("is_test_fixture: true", 'is_test_fixture: "true"', "is_test_fixture"),
    ],
)
def test_rejects_invalid_data(tmp_path: Path, original: str, replacement: str, error: str) -> None:
    path = tmp_path / "invalid.yaml"
    path.write_text(
        FIXTURE.read_text(encoding="utf-8").replace(original, replacement, 1),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match=error):
        read_regulation_file(path)


def test_accepts_largest_storable_points_without_rounding(tmp_path: Path) -> None:
    path = tmp_path / "points-limit.yaml"
    path.write_text(
        FIXTURE.read_text(encoding="utf-8")
        .replace("max_points: 20", "max_points: 999.99", 1)
        .replace("points_max: 2", "points_max: 999.99", 1)
        .replace("per_term_cap: 6", "per_term_cap: 999.99", 1),
        encoding="utf-8",
    )
    with pytest.warns(UserWarning, match="khác 100"):
        regulation = read_regulation_file(path)
    assert regulation.categories[0].max_points == 999.99
    assert regulation.rules[0].points_max == 999.99
    assert regulation.rules[0].per_term_cap == 999.99


@pytest.mark.parametrize(
    "document",
    [
        "code: one\ncode: two",
        "code: [broken",
        "options:\n  cap: 20\n  cap: 25",
        "code: !!python/object:builtins.object {}",
        "effective_from: 2026-02-31",
    ],
)
def test_rejects_malformed_or_ambiguous_yaml(tmp_path: Path, document: str) -> None:
    path = tmp_path / "invalid.yaml"
    path.write_text(document, encoding="utf-8")

    with pytest.raises(YAMLError):
        read_regulation_file(path)


def test_warns_when_caps_do_not_sum_to_100(tmp_path: Path) -> None:
    path = tmp_path / "caps.yaml"
    text = FIXTURE.read_text(encoding="utf-8").replace("max_points: 20", "max_points: 25", 1)
    path.write_text(text, encoding="utf-8")

    with pytest.warns(UserWarning, match="105"):
        regulation = read_regulation_file(path)

    assert regulation.categories[0].max_points == 25


def test_warns_when_rules_in_one_category_have_identical_conditions(
    tmp_path: Path,
) -> None:
    path = tmp_path / "overlap.yaml"
    text = FIXTURE.read_text(encoding="utf-8").replace("category: C3", "category: C2")
    text = text.replace(
        "features_any: [test_competition], roles_any: [competitor]",
        "roles_any: [participant], features_all: [test_attendance]",
    )
    path.write_text(text, encoding="utf-8")

    with pytest.warns(UserWarning, match="cùng điều kiện"):
        regulation = read_regulation_file(path)

    assert len(regulation.rules) == 3


@pytest.mark.parametrize("valid", [True, False])
def test_check_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, valid: bool) -> None:
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    path = FIXTURE
    if not valid:
        path = tmp_path / "invalid.yaml"
        path.write_text("code: invalid\n", encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.load_regulation",
            str(path),
            "--check",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )

    if valid:
        assert result.returncode == 0, result.stderr
        assert "TEST-FIXTURE-0: hợp lệ" in result.stdout
    else:
        assert result.returncode == 1
        assert "Tệp quy chế không hợp lệ" in result.stderr


def test_review_checklist_matches_the_exact_file_and_never_signs_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = REPO_ROOT / "data/regulation/hcmus_drl_tt40_2026_draft.yaml"
    output = tmp_path / "review.md"
    monkeypatch.setattr(
        sys, "argv", ["load_regulation", str(source), "--check", "--review-output", str(output)]
    )
    assert load_regulation.main() == 0
    checklist = output.read_text(encoding="utf-8")
    assert hashlib.sha256(source.read_bytes()).hexdigest() in checklist
    expected = read_regulation_file(source)
    assert len(expected.rules) == 29
    for rule in expected.rules:
        line = next(row for row in checklist.splitlines() if row.startswith(f"| {rule.code} |"))
        assert line.endswith("| [ ] | [ ] |")
    assert load_regulation.main() == 1
    assert output.read_text(encoding="utf-8") == checklist


def test_official_regulation_yaml_is_signed_verified_and_valid() -> None:
    official = REPO_ROOT / "data/regulation/hcmus_drl_tt40_2026.yaml"
    content = official.read_bytes()
    assert b"# VERIFY" not in content
    with warnings.catch_warnings(record=True) as notices:
        warnings.simplefilter("always", UserWarning)
        regulation = read_regulation_file(official)
    assert notices == []
    assert regulation.is_test_fixture is False
    assert (
        regulation.approved_by is not None
        and "M4" in regulation.approved_by
        and "M5" in regulation.approved_by
    )
    assert len(regulation.categories) == 5
    assert len(regulation.rules) == 29
