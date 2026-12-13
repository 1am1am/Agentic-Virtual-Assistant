"""M8-1 (A6): a 422 on POST /onboarding/1 or POST /profile re-renders what the student submitted."""

import re
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.contracts.common import CurrentUser
from app.contracts.profile import ProfileUpdate
from app.core.deps import csrf_protect, get_db, require_user
from app.main import create_app
from app.models.profile import StudentProfile
from app.modules.profile import service
from app.modules.profile.service import MAX_COHORT_LENGTH
from app.modules.profile.web import CAMPUSES, FACULTIES, FORMAT_LABELS, TAG_LABELS
from tests.m8_support import M8Env, clock, env  # noqa: F401

HX = {"HX-Request": "true"}
ROUTES = ["/onboarding/1", "/profile"]
LONG_COHORT = "K" * (MAX_COHORT_LENGTH + 1)


class Users:
    def __init__(self, m8: M8Env) -> None:
        self.alice = CurrentUser(id=m8.user(), email="a@example.com", display_name=None)
        self.current = self.alice


@pytest.fixture
def setup(clock, env: M8Env) -> Iterator[tuple[TestClient, Users, M8Env]]:  # noqa: F811
    users = Users(env)
    app = create_app(Settings(_env_file=None, secret_key="m" * 32))

    def _db() -> Iterator:
        session = env.session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[require_user] = lambda: users.current
    app.dependency_overrides[csrf_protect] = lambda: None
    with TestClient(app) as client:
        yield client, users, env


def _form(**over: object) -> dict[str, object]:
    campuses = list(CAMPUSES)[:2]
    data: dict[str, object] = {
        "faculty_code": list(FACULTIES)[0],
        "cohort": "K2024",
        "preferred_campus_codes": campuses,
        "preferred_formats": [FORMAT_LABELS[0][0]],
        "interest_tags": [t[0] for t in TAG_LABELS[:3]],
    }
    data.update(over)
    return data


def _tag(html: str, needle: str) -> str:
    """The opening tag (``<input ...>``) that contains ``needle``."""
    for m in re.finditer(r"<(?:input|select|fieldset)\b[^>]*>", html):
        if needle in m.group(0):
            return m.group(0)
    raise AssertionError(f"no tag containing {needle!r}")


def _described_by(html: str, tag: str) -> str:
    ref = re.search(r'aria-describedby="([^"]+)"', tag)
    assert ref, f"no aria-describedby in {tag}"
    target = re.search(rf'id="{re.escape(ref.group(1))}"[^>]*>([^<]*)<', html)
    assert target, f"no element with id={ref.group(1)}"
    return target.group(1)


def _checked(html: str, name: str) -> set[str]:
    values = set()
    for m in re.finditer(r"<input\b[^>]*>", html):
        t = m.group(0)
        if f'name="{name}"' in t and "checked" in t:
            values.add(re.search(r'value="([^"]*)"', t).group(1))
    return values


@pytest.mark.parametrize("headers", [{}, HX])
@pytest.mark.parametrize("path", ROUTES)
def test_422_keeps_submitted_values_and_marks_the_field(setup, path, headers) -> None:
    client, _, _ = setup
    data = _form(cohort=LONG_COHORT)
    r = client.post(path, data=data, headers=headers, follow_redirects=False)
    assert r.status_code == 422
    assert "HX-Trigger" not in r.headers
    html = r.text

    assert _checked(html, "preferred_campus_codes") == set(data["preferred_campus_codes"])
    assert _checked(html, "preferred_formats") == set(data["preferred_formats"])
    assert _checked(html, "interest_tags") == set(data["interest_tags"])
    faculty = data["faculty_code"]
    assert re.search(rf'<option value="{faculty}"\s+selected', html)

    cohort = _tag(html, 'id="cohort"')
    assert cohort.startswith("<select")
    assert 'aria-invalid="true"' in cohort
    assert "Chọn khóa trong danh sách (K19–K26)." in _described_by(html, cohort)
    assert html.count('role="alert"') == 1


@pytest.mark.parametrize("path", ROUTES)
def test_422_unknown_campus_marks_the_campus_group(setup, path) -> None:
    client, _, _ = setup
    r = client.post(path, data=_form(preferred_campus_codes=["ZZZ"]))
    assert r.status_code == 422
    group = _tag(r.text, "aria-invalid")
    assert _described_by(r.text, group)
    assert r.text.count('role="alert"') == 1


def test_422_invalid_faculty_is_marked_and_kept_out_of_the_db(setup) -> None:
    client, users, m8 = setup
    r = client.post("/profile", data=_form(faculty_code="khong_co"))
    assert r.status_code == 422
    faculty = _tag(r.text, 'id="faculty_code"')
    assert 'aria-invalid="true"' in faculty
    assert "Khoa không có trong danh sách." in _described_by(r.text, faculty)
    with m8.session() as check:
        row = check.get(StudentProfile, users.alice.id)
        assert row is None or row.faculty_code is None


def test_422_invalid_term_is_marked(setup) -> None:
    client, _, _ = setup
    r = client.post("/profile", data=_form(current_term_id="not-a-uuid"))
    assert r.status_code == 422
    if 'id="current_term_id"' in r.text:  # the select only renders when terms exist
        term = _tag(r.text, 'id="current_term_id"')
        assert 'aria-invalid="true"' in term
        assert _described_by(r.text, term)


@pytest.mark.parametrize("path", ROUTES)
def test_422_does_not_change_the_saved_profile(setup, path) -> None:
    client, users, m8 = setup
    assert (
        client.post("/profile", data=_form(cohort="K2020"), follow_redirects=False).status_code
        == 303
    )
    assert client.post(path, data=_form(cohort=LONG_COHORT)).status_code == 422
    with m8.session() as check:
        assert check.get(StudentProfile, users.alice.id).cohort == "K20"  # saved as its list entry


def test_resubmitting_a_valid_form_saves_it(setup) -> None:
    client, _, _ = setup
    assert client.post("/onboarding/1", data=_form(cohort=LONG_COHORT)).status_code == 422
    ok = client.post("/onboarding/1", data=_form(), follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == "/onboarding?step=2"

    assert client.post("/profile", data=_form(cohort=LONG_COHORT)).status_code == 422
    htmx = client.post("/profile", data=_form(), headers=HX)
    assert htmx.status_code == 204
    assert htmx.headers["HX-Redirect"] == "/profile?saved=true"
    assert htmx.headers["HX-Trigger"] == "profileSaved"
    plain = client.post("/profile", data=_form(), follow_redirects=False)
    assert plain.status_code == 303 and plain.headers["location"] == "/profile?saved=true"


def test_onboarding_skip_still_works(setup) -> None:
    client, _, _ = setup
    r = client.post("/onboarding/1", data={"action": "skip"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/onboarding?step=2"


@pytest.mark.parametrize("path", ["/onboarding?step=1", "/profile"])
def test_the_intake_is_a_list_from_k19_to_the_newest_intake(setup, path) -> None:
    """Students pick their intake (2026-12-13); the clock is 18/11/2026, so the newest is K26."""
    client, _, _ = setup
    html = client.get(path).text
    select = re.search(r'<select id="cohort".*?</select>', html, re.DOTALL)
    assert select, "the intake is not a list"
    values = re.findall(r'<option value="([^"]*)"', select.group(0))
    assert values == ["", *(f"K{n}" for n in range(19, 27))]


def test_an_older_spelling_preselects_its_list_entry(setup) -> None:
    client, users, m8 = setup
    with m8.session() as db:  # the service keeps any text; the form now offers a list
        service.update_profile(db, users.alice.id, ProfileUpdate(cohort="2024"))
        db.commit()
    html = client.get("/profile").text
    assert re.search(r'<option value="K24"\s+selected', html)


@pytest.mark.parametrize("cohort", ["K18", "K27", "Khoa học", "2030"])
def test_an_intake_outside_the_list_is_refused(setup, cohort) -> None:
    client, users, m8 = setup
    r = client.post("/profile", data=_form(cohort=cohort))
    assert r.status_code == 422
    assert "Chọn khóa trong danh sách (K19–K26)." in r.text
    with m8.session() as check:
        row = check.get(StudentProfile, users.alice.id)
        assert row is None or row.cohort is None
