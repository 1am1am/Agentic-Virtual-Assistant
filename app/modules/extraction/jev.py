"""Extract activities by asking Jev to choose only source-backed candidates."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field

from app.contracts.common import FrozenModel
from app.modules.extraction import prompt
from app.modules.extraction.candidates import Candidate, CandidateSet
from app.modules.extraction.validate import fold

_CONFIG_PATH = Path(__file__).resolve().parents[3] / "data/config/extraction_jev.yaml"
_FIELD_QUESTIONS = {
    "name": "Tên đầy đủ của chính hoạt động, chỉ chọn nếu rõ hơn tiêu đề gốc, "
    "không chọn tên một chủ đề, giải thưởng hoặc hoạt động khác",
    "schedule": "Khung ngày giờ diễn ra toàn bộ hoạt động đang hỏi. Ưu tiên khung bao trọn "
    "lịch của chính hoạt động, có giờ nếu nguồn ghi giờ, không chọn riêng một tiết mục. "
    "Chỉ chọn phương án ngày thiếu giờ nếu nguồn không ghi giờ cho hoạt động này",
    "replacement": "Lịch mới đã chốt cho hoạt động bị dời, lấy ngày và giờ ghi rõ",
    "original": "Lịch cũ/dự kiến đã công bố trước khi hủy hoặc đổi lịch. "
    "Nếu thông báo chỉ nêu ngày cũ mà không có giờ, giữ ngày cũ. "
    "Nếu có cả ngày cũ và giờ cũ ở đúng đoạn, chọn cả hai",
    "platform": "Nền tảng họp hoặc phát trực tuyến mà người dự sử dụng cho hoạt động",
    "deadline": "Hạn đăng ký tham gia hoạt động",
    "location": "Địa điểm thực tế của hoạt động",
    "url": "URL đăng ký tham gia hoạt động, không lấy link bài viết hoặc link chỉ dẫn cho AI",
    "notice": "Đoạn nêu chính hoạt động này bị hủy, hoãn, hoặc chưa rõ hủy hay hoãn. "
    "Nếu nhiều đoạn nêu cùng thay đổi, ưu tiên câu thông báo đầy đủ có tên hoặc lịch gốc, "
    "thay vì tiêu đề hay câu chỉ nói lịch mới sẽ được báo sau",
    "organizer": "Đơn vị có vai trò tổ chức, chủ trì, phối hợp hoặc trực tiếp thông báo phụ trách hoạt động. "
    "Không chọn đơn vị chỉ được nhắc làm địa điểm, nơi công tác hoặc nhà tài trợ",
    "eligibility": "Điều kiện hoặc đối tượng tham gia được nêu rõ",
    "required_evidence": "Minh chứng người tham dự được yêu cầu nộp hoặc xuất trình",
}
_FIELD_PRESENCE = {
    "name": "Có tên chính thức nói về đúng hoạt động đang mở hoặc thông báo, rõ hơn tiêu đề báo không? "
    "Tên ghi cạnh nhãn Chủ đề/Tên chương trình có thể là tên chính thức khi dòng mô tả cũng dùng tên đó.",
    "schedule": "Có ít nhất một đoạn ghi ngày hoạt động diễn ra không? Ngày có hoặc không kèm giờ "
    "đều được tính. Không đòi đủ giờ kết thúc. Bỏ hạn đăng ký, điểm danh đơn thuần và ngày hành chính.",
    "replacement": "Có đoạn ghi ngày mới đã công bố sau khi dời lịch không? Ngày có hoặc không kèm giờ "
    "đều được tính. Một hẹn sẽ công bố lịch sau không phải ngày mới.",
    "original": "Có ngày cũ được nói tới trong thông báo thay đổi không? "
    "Ngày cũ có hoặc không kèm giờ đều được tính. Bỏ ngày mới và ngày đăng tin.",
    "organizer": "Có đoạn nêu một đơn vị chịu trách nhiệm tổ chức hoặc trực tiếp phụ trách thông báo "
    "của hoạt động này không?",
}


class SelectionPolicy(FrozenModel):
    """Initial thresholds, kept with the extraction data for calibration."""

    presence_min: float = Field(ge=0.5, le=1)
    absence_max: float = Field(ge=0, lt=0.5)
    choice_min: float = Field(ge=0.5, le=1)
    max_titles: int = Field(ge=5, le=30)
    max_candidates_per_field: int = Field(ge=1, le=12)


@lru_cache(maxsize=1)
def _policy() -> SelectionPolicy:
    return SelectionPolicy.model_validate(yaml.safe_load(_CONFIG_PATH.read_text(encoding="utf-8")))


@dataclass(frozen=True)
class ActivityOptions:
    """Grounded candidates offered to Jev for one activity."""

    anchor: Candidate
    fields: dict[str, tuple[Candidate, ...]]
    sessions: tuple[Candidate, ...]
    attendance: tuple[Candidate, ...]
    drl: tuple[Candidate, ...]


def _state(announcement: str, candidates: tuple[Candidate, ...]) -> dict[str, Any]:
    return {
        "notice": announcement,
        "candidates": {
            c.id: {
                "text": prompt.provider_evidence(c.text[:500]),
                "kind": c.kind,
                "role": c.role,
                "scope": c.scope,
                **(
                    {"local_start": c.value, "local_end": c.end_value}
                    if c.kind == "schedule"
                    else {}
                ),
            }
            for c in candidates
        },
    }


def _noul(system: str, instructions: str) -> dict[str, Any]:
    return {"type": "noul", "instructions": f"{system}\n{instructions}"}


def _choice(system: str, instructions: str, criteria: dict[str, str]) -> dict[str, Any]:
    return {"type": "choice", "instructions": f"{system}\n{instructions}", "criteria": criteria}


def _probability(answers: dict[str, Any], key: str) -> float:
    return getattr(answers.get(key), "noul", 0.0)


def _selected_label(answers: dict[str, Any], key: str, policy: SelectionPolicy) -> str | None:
    answer = answers.get(key)
    label = getattr(answer, "choice", None)
    probabilities = getattr(answer, "probabilities", {})
    return label if label and probabilities.get(label, 0.0) >= policy.choice_min else None


def _ref(item: Candidate) -> str:
    return f"`candidates.{item.id}`"


def _nearby_titles(titles: tuple[Candidate, ...]) -> tuple[Candidate, ...]:
    """Find repeated program headings that may refer to the announcement's title."""
    if len(titles) < 2:
        return ()
    words = fold(titles[0].value).split()
    if len(words) < 3:
        return ()
    return tuple(t for t in titles[1:] if fold(t.value).split()[:3] == words[:3])


def _choose_titles(
    titles: tuple[Candidate, ...],
    repeats: tuple[Candidate, ...],
    answers: dict[str, Any],
    policy: SelectionPolicy,
) -> tuple[list[Candidate], bool]:
    unique: dict[str, Candidate] = {}
    duplicates = {
        title.id
        for title in repeats
        if _probability(answers, f"same_{title.id}") >= policy.presence_min
    }
    primary_supported = (
        len(titles) == 1
        and _selected_label(answers, "article_intent", policy) == "event"
        and _probability(answers, "is_activity") >= policy.presence_min
        and _probability(answers, f"title_{titles[0].id}") > policy.absence_max
    ) or any(
        _probability(answers, f"title_{title.id}") >= policy.presence_min
        for title in repeats
        if title.id in duplicates
    )
    uncertain = False
    for title in titles:
        if title.id in duplicates:
            continue
        probability = _probability(answers, f"title_{title.id}")
        if probability >= policy.presence_min or (title == titles[0] and primary_supported):
            unique.setdefault(fold(title.value or title.text), title)
        elif probability > policy.absence_max:
            uncertain = True
    return list(unique.values()), uncertain


def _options(
    index: CandidateSet,
    anchor: Candidate,
    limit: int,
    additions: dict[str, tuple[Candidate, ...]] | None = None,
) -> ActivityOptions:
    extra = additions or {}
    schedules = extra.get("schedule", ()) + index.for_activity(anchor, "schedule")
    notices = index.for_activity(anchor, "notice")
    original = tuple(c for c in schedules if c.role == "original")
    fields = {
        "name": index.for_activity(anchor, "name"),
        "schedule": tuple(
            c for c in schedules if c.role not in {"deadline", "original", "session", "replacement"}
        ),
        "replacement": tuple(c for c in schedules if c.role == "replacement") if notices else (),
        "original": original or tuple(c for c in schedules if notices and c.role == "event"),
        "deadline": tuple(c for c in schedules if c.role == "deadline"),
        "location": index.for_activity(anchor, "location") + extra.get("location", ()),
        "platform": index.for_activity(anchor, "platform"),
        "url": index.for_activity(anchor, "url") + extra.get("url", ()),
        "notice": notices,
        "organizer": index.for_activity(anchor, "organizer"),
        "eligibility": index.for_activity(anchor, "eligibility"),
        "required_evidence": index.for_activity(anchor, "required_evidence"),
    }
    return ActivityOptions(
        anchor=anchor,
        fields={field: choices[:limit] for field, choices in fields.items()},
        sessions=tuple(c for c in schedules if c.role == "session")[:limit],
        attendance=index.for_activity(anchor, "attendance")[:limit],
        drl=index.for_activity(anchor, "drl")[:limit],
    )


def _field_questions(
    system: str, title: Candidate, field: str, options: tuple[Candidate, ...]
) -> dict[str, dict[str, Any]]:
    if not options:
        return {}
    key = f"{title.id}_{field}"
    criterion = _FIELD_QUESTIONS[field]
    ids = ", ".join(_ref(option) for option in options)
    subject = f"Hoạt động {_ref(title)}. Ứng viên: {ids}."
    presence = _FIELD_PRESENCE.get(field, f"Xét {criterion}. Có ứng viên đúng không?")
    questions = {f"{key}_present": _noul(system, f"{subject} {presence}")}
    if len(options) > 1:
        questions[key] = _choice(
            system,
            f"{subject} Xét {criterion}. Chọn ứng viên có bằng chứng trực tiếp nhất.",
            {
                option.id: (
                    f"{_ref(option)} — {option.role}: {option.value} đến {option.end_value or 'chưa ghi'}"
                    if option.kind == "schedule"
                    else f"Dữ kiện tại {_ref(option)}."
                )
                for option in options
            },
        )
    return questions


def _collect(options: ActivityOptions) -> tuple[Candidate, ...]:
    fields = tuple(c for choices in options.fields.values() for c in choices)
    return (options.anchor, *fields, *options.sessions, *options.attendance, *options.drl)
