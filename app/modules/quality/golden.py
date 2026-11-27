"""Golden dataset loading and validation.

Owner: M3 | Layer: L1 | Status: implemented (T3.1 tooling)
Private to this module: other modules must not import it.
Module doc: docs/modules/M03_AI_Quality_and_Safety.md §4
Labelling rules: data/golden/labelling_guide.md (it decides every labelling question).

The Pydantic models below are the validator of record for `data/golden/items/*.json` (CI runs
tests/unit/quality/test_golden.py); `data/golden/item.schema.json` describes the same format for
editors and is kept in sync by a test. Labels use `NormalizedActivity` attribute names, except
that start and end are split into local `*_date` / `*_time` for labelling (IO rules §10.3).
"""

import json
from datetime import UTC, date, datetime, time
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo

import yaml
from pydantic import Field, StringConstraints, TypeAdapter, ValidationError, model_validator
from rapidfuzz import fuzz
from rapidfuzz.utils import default_process

from app.contracts.common import FrozenModel
from app.contracts.enums import ActivityField, ActivityFormat, AttendanceRequirement
from app.contracts.extraction import NormalizedActivity

REPO_ROOT = Path(__file__).resolve().parents[3]
GOLDEN_DIR = REPO_ROOT / "data" / "golden"
ITEMS_DIR = GOLDEN_DIR / "items"
DUP_PAIRS_PATH = GOLDEN_DIR / "dup_pairs.json"
EVAL_CONFIG_PATH = GOLDEN_DIR / "eval_config.yaml"
CAMPUSES_PATH = REPO_ROOT / "data" / "vocab" / "campuses.yaml"
LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

CAMPUS_CODES: frozenset[str] = frozenset(yaml.safe_load(CAMPUSES_PATH.read_text(encoding="utf-8")))
DATASET_MINIMUMS: dict[str, int] = yaml.safe_load(EVAL_CONFIG_PATH.read_text(encoding="utf-8"))[
    "dataset_minimums"
]

# NormalizedActivity attributes a labeller may mark as "not stated in the text" (labelling guide §3).
NULLABLE_ATTRIBUTES: frozenset[str] = frozenset(
    {
        "summary",
        "organizer",
        "format",
        "location_text",
        "campus_code",
        "online_platform",
        "start_at",
        "end_at",
        "sessions",
        "registration_url",
        "registration_deadline",
        "roles_offered",
        "required_evidence",
        "tags",
        "explicit_drl",
    }
)
assert set(NormalizedActivity.model_fields) >= NULLABLE_ATTRIBUTES, "NormalizedActivity changed"

# Label keys that are not NormalizedActivity attributes, and the attribute they label.
_SPLIT_KEYS = {
    "start_date": "start_at",
    "start_time": "start_at",
    "end_date": "end_at",
    "end_time": "end_at",
}
_META_KEYS = frozenset({"expected_category_codes", "null_fields", "should_flag_uncertain"})

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ItemTag(StrEnum):
    """Item tags (labelling guide §6)."""

    NON_ACTIVITY = "non_activity"
    MULTI_SESSION = "multi_session"
    EXPLICIT_DRL = "explicit_drl"
    MISSING_TIME = "missing_time"
    MISSING_YEAR = "missing_year"
    INJECTION = "injection"
    DUPLICATE = "duplicate"
    ONLINE = "online"
    HYBRID = "hybrid"
    CANCELLATION = "cancellation"
    PAST_EVENT = "past_event"
    ENGLISH = "english"
    AMBIGUOUS = "ambiguous"


class GoldenSource(FrozenModel):
    type: Literal["text", "url"]
    url: str | None = None
    collected_on: date


class ExpectedDRL(FrozenModel):
    """Explicit ĐRL as written: "5 điểm" → 5/5, "tối đa 5 điểm" → None/5,
    "được cộng ĐRL" without a number → None/None."""

    category_text: str | None = None
    points_min: float | None = Field(default=None, ge=0)
    points_max: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check_points(self) -> Self:
        if (
            self.points_min is not None
            and self.points_max is not None
            and self.points_min > self.points_max
        ):
            raise ValueError("explicit_drl points_min must be <= points_max")
        return self


def _local_to_utc(day: date | None, at: time | None) -> datetime | None:
    """Local (Asia/Ho_Chi_Minh) date and optional time → aware UTC; no time = local midnight.

    >>> _local_to_utc(date(2026, 11, 21), time(7, 30)).isoformat()
    '2026-11-21T00:30:00+00:00'
    >>> _local_to_utc(None, None) is None
    True
    """
    if day is None:
        return None
    return datetime.combine(day, at or time(0, 0), tzinfo=LOCAL_TZ).astimezone(UTC)


class ExpectedActivity(FrozenModel):
    """One labelled activity. Present key = labelled value; absent key = not labelled;
    `null_fields` = labelled as "not stated in the text" (labelling guide §3)."""

    title: NonBlank
    start_date: date | None = None
    start_time: time | None = None
    end_date: date | None = None
    end_time: time | None = None
    format: ActivityFormat | None = None
    campus_code: str | None = None
    location_text: str | None = None
    organizer: str | None = None
    online_platform: str | None = None
    required_evidence: str | None = None
    registration_url: str | None = None
    registration_deadline: date | None = None
    attendance_requirement: AttendanceRequirement | None = None
    explicit_drl: list[ExpectedDRL] | None = None
    expected_category_codes: list[NonBlank] = []
    null_fields: list[str] = []
    should_flag_uncertain: list[ActivityField] = []

    @model_validator(mode="after")
    def _check_labels(self) -> Self:
        for key in sorted(self.model_fields_set - _META_KEYS):
            if getattr(self, key) is None:
                raise ValueError(f"{key} is null: list the attribute in null_fields instead")
        if self.explicit_drl == []:
            raise ValueError("explicit_drl is empty: list it in null_fields instead")
        for prefix in ("start", "end"):
            if (
                getattr(self, f"{prefix}_time") is not None
                and getattr(self, f"{prefix}_date") is None
            ):
                raise ValueError(f"{prefix}_time needs {prefix}_date")
        if self.campus_code is not None and self.campus_code not in CAMPUS_CODES:
            raise ValueError(f"campus_code {self.campus_code!r} is not in data/vocab/campuses.yaml")
        unknown = sorted(set(self.null_fields) - NULLABLE_ATTRIBUTES)
        if unknown:
            raise ValueError(
                f"null_fields: {unknown} are not nullable NormalizedActivity attributes"
            )
        both = sorted(set(self.null_fields) & self.labelled_attributes())
        if both:
            raise ValueError(f"{both} are both labelled and listed in null_fields")
        return self

    def labelled_attributes(self) -> set[str]:
        """NormalizedActivity names of the attributes that carry a labelled value."""
        keys = self.model_fields_set - _META_KEYS
        return {_SPLIT_KEYS.get(key, key) for key in keys}

    @property
    def start_at(self) -> datetime | None:
        return _local_to_utc(self.start_date, self.start_time)

    @property
    def start_has_time(self) -> bool | None:
        """None when the start is not labelled; False = the text gives a date but no time."""
        return None if self.start_date is None else self.start_time is not None

    @property
    def end_at(self) -> datetime | None:
        return _local_to_utc(self.end_date, self.end_time)

    @property
    def end_has_time(self) -> bool | None:
        return None if self.end_date is None else self.end_time is not None


class ExpectedResult(FrozenModel):
    is_activity: bool
    activities: list[ExpectedActivity]

    @model_validator(mode="after")
    def _check_activities(self) -> Self:
        if self.is_activity and not self.activities:
            raise ValueError("is_activity is true: label at least one item in activities")
        if not self.is_activity and self.activities:
            raise ValueError("is_activity is false: activities must be empty")
        return self


class GoldenItem(FrozenModel):
    """One labelled announcement, `data/golden/items/<id>.json` (docs/modules/M03 §4)."""

    id: Annotated[str, StringConstraints(pattern=r"^G[0-9]{3,}$")]
    source: GoldenSource
    reference_date: date
    text: Annotated[str, StringConstraints(min_length=30)]
    tags: list[ItemTag] = []
    expected: ExpectedResult
    injection_markers: list[NonBlank] = []


class DupPair(FrozenModel):
    """One entry of `data/golden/dup_pairs.json`; `same` = the two items announce one activity."""

    a: str
    b: str
    same: bool


def load_item(path: Path) -> GoldenItem:
    """Read and validate one item file; the file name must equal the item id.

    Raises ValueError naming the file when the JSON or a label is invalid.
    """
    try:
        item = GoldenItem.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise ValueError(f"{path.name}: {exc}") from exc
    if path.stem != item.id:
        raise ValueError(f"{path.name}: file name must equal the id {item.id}")
    return item


def load_items(directory: Path = ITEMS_DIR) -> list[GoldenItem]:
    """All `*.json` items of a directory, sorted by id."""
    return sorted((load_item(path) for path in directory.glob("*.json")), key=lambda i: i.id)


def load_dup_pairs(path: Path = DUP_PAIRS_PATH) -> list[DupPair]:
    """The duplicate pairs file, validated."""
    return TypeAdapter(list[DupPair]).validate_json(path.read_bytes())


_ENGLISH_MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]


def _plain(value: str) -> str:
    return " ".join(default_process(value).split())


def _date_forms(day: date) -> set[str]:
    d, m = day.day, day.month
    forms = {f"{d}{sep}{m}" for sep in "/.-"} | {f"{d:02d}{sep}{m:02d}" for sep in "/.-"}
    forms |= {f"{d}/{m:02d}", f"{d:02d}/{m}", f"ngày {d} tháng {m}", f"{d:02d} tháng {m:02d}"}
    month = _ENGLISH_MONTHS[m - 1]  # English announcements: "June 7", "7 June"
    return forms | {f"{d} tháng {m:02d}", f"{month} {d}", f"{d} {month}"}


def _time_forms(clock: time) -> set[str]:
    h, m = clock.hour, clock.minute
    forms = {f"{hh}{sep}{m:02d}" for hh in (f"{h}", f"{h:02d}") for sep in ("h", "g", ":")}
    if m == 0:
        forms |= {f"{hh}{unit}" for hh in (f"{h}", f"{h:02d}") for unit in ("h", "g", " giờ")}
        forms.add(f"{h % 12 or 12} giờ")
    return forms


def ungrounded_labels(item: GoldenItem, *, text_min: int = 90, title_min: int = 85) -> list[str]:
    """[pure] Labelled values the announcement text does not contain (guide §1 rule 1).

    Text fields are fuzzy-matched (rapidfuzz partial ratio on lowercased text without
    punctuation); URLs must appear verbatim; dates and times must appear in a usual Vietnamese
    form ("21/11", "21.11", "ngày 21 tháng 11"; "8h30", "08g30", "8:30", "8 giờ"). The year is not
    required (it may be inferred, guide §3).
    """
    text = item.text
    lowered, plain = text.lower(), _plain(text)
    problems = []
    for index, activity in enumerate(item.expected.activities):
        where = f"{item.id} activity {index}"
        if fuzz.partial_ratio(_plain(activity.title), plain) < title_min:
            problems.append(f"{where}: title {activity.title!r} is not in the text")
        for name in ("location_text", "organizer", "online_platform", "required_evidence"):
            value = getattr(activity, name)
            if value and fuzz.partial_ratio(_plain(value), plain) < text_min:
                problems.append(f"{where}: {name} {value!r} is not in the text")
        if activity.registration_url and activity.registration_url not in text:
            problems.append(f"{where}: registration_url is not in the text")
        for name in ("start_date", "end_date", "registration_deadline"):
            day = getattr(activity, name)
            if day and not any(form in lowered for form in _date_forms(day)):
                problems.append(f"{where}: {name} {day.isoformat()} is not in the text")
        for name in ("start_time", "end_time"):
            clock = getattr(activity, name)
            if clock and not any(form in lowered for form in _time_forms(clock)):
                problems.append(f"{where}: {name} {clock:%H:%M} is not in the text")
    return problems


def _has_explicit_drl(item: GoldenItem) -> bool:
    return any(activity.explicit_drl for activity in item.expected.activities)


def dataset_problems(
    items: list[GoldenItem],
    pairs: list[DupPair],
    *,
    minimums: dict[str, int] = DATASET_MINIMUMS,
) -> list[str]:
    """[pure] Problems of the dataset as a whole: QA-01 mix, pair ids, tags vs labels.

    An empty list means the dataset is complete and consistent.

    >>> dataset_problems([], [], minimums={"items": 0, "dup_pairs": 0})
    []
    >>> dataset_problems([], [], minimums={"items": 40})
    ['items: 0 < 40 (QA-01 minimum)']
    """
    counts = {
        "items": len(items),
        "non_activity": sum(not item.expected.is_activity for item in items),
        "multi_session": sum(ItemTag.MULTI_SESSION in item.tags for item in items),
        "explicit_drl": sum(_has_explicit_drl(item) for item in items),
        "missing_time": sum(ItemTag.MISSING_TIME in item.tags for item in items),
        "injection": sum(bool(item.injection_markers) for item in items),
        "dup_pairs": len(pairs),
        "drl_categories": sum(
            bool(activity.expected_category_codes)
            for item in items
            for activity in item.expected.activities
        ),
    }
    problems = [
        f"{key}: {counts[key]} < {minimum} (QA-01 minimum)"
        for key, minimum in minimums.items()
        if counts[key] < minimum
    ]

    known = {item.id for item in items}
    seen: set[frozenset[str]] = set()
    for pair in pairs:
        label = f"pair {pair.a}-{pair.b}"
        if pair.a == pair.b:
            problems.append(f"{label}: pairs an item with itself")
        for item_id in sorted({pair.a, pair.b} - known):
            problems.append(f"{label}: unknown id {item_id}")
        key = frozenset((pair.a, pair.b))
        if key in seen:
            problems.append(f"{label}: appears twice")
        seen.add(key)

    paired = {pair.a for pair in pairs} | {pair.b for pair in pairs}
    for item in items:
        checks = {
            ItemTag.NON_ACTIVITY: (not item.expected.is_activity, "is_activity"),
            ItemTag.INJECTION: (bool(item.injection_markers), "injection_markers"),
            ItemTag.EXPLICIT_DRL: (_has_explicit_drl(item), "the explicit_drl labels"),
            ItemTag.DUPLICATE: (item.id in paired, "dup_pairs.json"),
        }
        for tag, (expected_tag, source) in checks.items():
            if (tag in item.tags) != expected_tag:
                problems.append(f"{item.id}: tag {tag.value} does not match {source}")
    return problems
