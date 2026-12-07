"""Extract activities by asking Jev to choose only source-backed candidates."""

import logging
import re
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from itertools import combinations
from pathlib import Path
from time import monotonic
from typing import Any

import yaml
from pydantic import Field

from app.config import JEV_EXTRACTION_PROMPT_VERSION, Settings
from app.contracts.common import FrozenModel
from app.contracts.enums import (
    ActivityFormat,
    ActivityTag,
    AttendanceRequirement,
    LLMPurpose,
    NoticeKind,
    ParticipantRole,
)
from app.contracts.extraction import (
    ExtractionOutputLLM,
    LLMActivity,
    LLMEligibility,
    LLMExplicitDRL,
    LLMFieldEvidence,
    LLMNotice,
    LLMSession,
)
from app.core.errors import LLMOutputInvalidError, LLMUnavailableError
from app.llm import gateway
from app.llm.prompts import load_prompt, render_user
from app.llm.schema import LLMResult
from app.modules.extraction import jev_assist, prompt
from app.modules.extraction.candidates import Candidate, CandidateSet, build_candidates
from app.modules.extraction.normalize import MAX_ACTIVITIES
from app.modules.extraction.validate import fold, without_ai_directives
from app.modules.extraction.vocab import VOCAB_DIR

logger = logging.getLogger(__name__)

_TABLE_TEMPLATE_VERSION = "extraction/v19"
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
_NOTICE_OPTIONS = {
    "none": "Bài thông báo hoạt động như bình thường",
    "cancelled": "Toàn bộ hoạt động này bị hủy",
    "postponed": "Hoạt động này bị dời hoặc tạm hoãn",
    "unclear": "Có thay đổi khiến lịch gốc không còn chắc chắn, chưa rõ hủy hay hoãn",
}
_INTENT_OPTIONS = {
    "event": (
        "Thông báo trực tiếp về một chương trình sinh viên cụ thể: mời tham dự, đăng ký, "
        "lịch, tổng kết hoặc hủy/hoãn đúng chương trình. Hoạt động sinh hoạt công dân, "
        "ngoại khóa, hội thảo nghề nghiệp hoặc workshop có thể thuộc nhóm này."
    ),
    "academic_admin": (
        "Lịch học, thời khóa biểu môn, lịch thi, đăng ký học phần, thời hạn phúc khảo, "
        "hủy lớp tín chỉ hoặc thông báo nghỉ học theo lịch chung."
    ),
    "job_listing": "Tin tuyển nhân viên hoặc đăng tuyển một vị trí công việc, không có sự kiện sinh viên.",
    "paperwork_only": (
        "Chỉ nộp, nhận hay bổ sung giấy tờ, hồ sơ xét thưởng, minh chứng, kết quả hoặc lệ phí. "
        "Có thể nhắc đến sự kiện đã qua làm bối cảnh, nhưng sự kiện không phải nội dung thông báo."
    ),
    "unknown": "Không đủ căn cứ để xếp nhóm theo nội dung chính.",
}
_ATTENDANCE_OPTIONS = {
    "all_sessions": "Phải học đủ tất cả buổi/chuyên đề, dù được chọn một lớp cho mỗi chuyên đề.",
    "any_one_session": "Người tham dự chỉ cần chọn một buổi cho toàn bộ hoạt động.",
    "specific_sessions": "Nhóm/lớp/ngành khác nhau được chỉ định giờ hoặc buổi khác nhau.",
    "unknown": "Nguồn chưa yêu cầu rõ phải dự buổi nào. Chỉ có ưu đãi hoàn phí cũng thuộc nhóm này.",
}
_FORMAT_OPTIONS = {
    "offline": "Tham gia trực tiếp",
    "online": "Tham gia qua nền tảng trực tuyến",
    "hybrid": "Tham gia cả trực tiếp lẫn trực tuyến",
    "unknown": "Nguồn chưa ghi rõ hình thức",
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


@lru_cache(maxsize=1)
def _tag_options() -> dict[str, str]:
    labels = yaml.safe_load((VOCAB_DIR / "activity_tags.yaml").read_text(encoding="utf-8"))
    return {tag.value: labels[tag.value] for tag in ActivityTag if tag.value in labels}


_ROLE_OPTIONS = {
    ParticipantRole.PARTICIPANT: "người tham dự",
    ParticipantRole.VOLUNTEER: "tình nguyện viên",
    ParticipantRole.COMPETITOR: "thí sinh hoặc vận động viên",
    ParticipantRole.ORGANIZER: "thành viên được tuyển vào ban tổ chức",
}


@dataclass(frozen=True)
class ActivityOptions:
    """Grounded candidates offered to Jev for one activity."""

    anchor: Candidate
    fields: dict[str, tuple[Candidate, ...]]
    sessions: tuple[Candidate, ...]
    attendance: tuple[Candidate, ...]
    drl: tuple[Candidate, ...]


def prompt_version(assist: bool) -> str:
    return jev_assist.ASSIST_PROMPT_VERSION if assist else JEV_EXTRACTION_PROMPT_VERSION


def _remaining(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise LLMUnavailableError()
    return remaining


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


def _questions(system: str, options: ActivityOptions) -> dict[str, dict[str, Any]]:
    anchor = options.anchor
    subject = f"Chỉ xét hoạt động {_ref(anchor)}."
    questions = {
        f"{anchor.id}_format": _choice(
            system, f"{subject} Hình thức diễn ra được ghi trong nguồn?", _FORMAT_OPTIONS
        ),
        f"{anchor.id}_attendance": _choice(
            system,
            f"{subject} Yêu cầu tham dự các buổi là gì? "
            "Xét điều kiện học đủ chuyên đề hoặc phân buổi theo ngành/nhóm. "
            "Việc lịch nằm trong tệp hoặc thiếu giờ không quyết định chuyên cần.",
            _ATTENDANCE_OPTIONS,
        ),
        f"{anchor.id}_is_recap": _noul(
            system, f"{subject} Nội dung là bài tổng kết sau khi hoạt động đã diễn ra không?"
        ),
    }
    questions[f"{anchor.id}_tag"] = _choice(
        system, f"{subject} Nhãn chủ đề chính được căn cứ trong nguồn?", _tag_options()
    )
    for role, meaning in _ROLE_OPTIONS.items():
        questions[f"{anchor.id}_role_{role.value}"] = _noul(
            system,
            f"{subject} Sinh viên được mời tham gia với vai trò {meaning} không?",
        )
    for field, choices in options.fields.items():
        questions.update(_field_questions(system, anchor, field, choices))
    if options.fields["notice"]:
        questions[f"{anchor.id}_notice_kind"] = _choice(
            system, f"{subject} Loại thông báo về tình trạng hoạt động?", _NOTICE_OPTIONS
        )
        if len(options.fields["notice"]) > 1:
            for item in options.fields["notice"]:
                questions[f"{anchor.id}_notice_support_{item.id}"] = _noul(
                    system,
                    f"{subject} Đoạn {_ref(item)} trực tiếp nêu hoạt động bị hủy, hoãn "
                    "hoặc không còn diễn ra theo lịch gốc không? Một câu chỉ hẹn thông báo "
                    "lịch mới hoặc một đề mục không đề cập việc đó là không.",
                )
    for item in options.sessions:
        questions[f"{anchor.id}_session_{item.id}"] = _noul(
            system,
            f"{subject} Ứng viên {_ref(item)} có phải một buổi riêng theo lịch hiện hành không?",
        )
    if options.sessions or options.attendance:
        questions[f"{anchor.id}_all_required"] = _noul(
            system,
            f"{subject} Văn bản quy định phải tham dự đầy đủ mọi buổi hoặc mọi chuyên đề "
            "để hoàn thành hoạt động, kể cả khi được chọn lớp cho từng chuyên đề, đúng không? "
            "Việc thưởng hoặc hoàn phí khi tham gia đủ không tự nó là quy định bắt buộc.",
        )
        questions[f"{anchor.id}_assigned_sessions"] = _noul(
            system,
            f"{subject} Văn bản phân rõ nhóm sinh viên khác nhau tham gia buổi/khung giờ "
            "khác nhau, và mỗi người phải theo đúng phần được phân, đúng không? "
            "Việc tự đăng ký một lớp học cho mỗi chuyên đề không tính là phân cố định.",
        )
    for item in options.drl:
        questions[f"{anchor.id}_drl_{item.id}"] = _noul(
            system,
            f"{subject} Đoạn {_ref(item)} có hứa cộng điểm rèn luyện cho người tham gia không?",
        )
    for first, second in _potential_duplicate_claims(options.drl):
        questions[_claim_pair_key(anchor, first, second)] = _noul(
            system,
            f"{subject} Hai đoạn {_ref(first)} và {_ref(second)} lặp lại cùng một lần "
            "được cộng điểm cho cùng việc tham gia hoạt động? Điều kiện điểm danh "
            "và đoạn tổng hợp quyền lợi có thể mô tả cùng một khoản. Trả không "
            "nếu hai khoản được cộng riêng hoặc dành cho các vai trò, nội dung khác nhau.",
        )
    return questions


def _potential_duplicate_claims(
    items: tuple[Candidate, ...],
) -> tuple[tuple[Candidate, Candidate], ...]:
    return tuple(
        (first, second)
        for first, second in combinations(items, 2)
        if (first.points_min is not None or first.points_max is not None)
        and (first.points_min, first.points_max) == (second.points_min, second.points_max)
    )


def _claim_pair_key(anchor: Candidate, first: Candidate, second: Candidate) -> str:
    return f"{anchor.id}_claim_same_{first.id}_{second.id}"


def _claims(
    options: ActivityOptions, answers: dict[str, Any], policy: SelectionPolicy
) -> tuple[list[LLMExplicitDRL], str | None]:
    accepted = [
        item
        for item in options.drl
        if _probability(answers, f"{options.anchor.id}_drl_{item.id}") >= policy.presence_min
    ]
    ambiguous = None
    for first, second in _potential_duplicate_claims(tuple(accepted)):
        if first not in accepted or second not in accepted:
            continue
        same = _probability(answers, _claim_pair_key(options.anchor, first, second))
        if same >= policy.presence_min:
            accepted.remove(second)
        elif same > policy.absence_max:
            ambiguous = second.text
    return [
        LLMExplicitDRL(
            category_text=None,
            points_text=item.text,
            points_min=item.points_min,
            points_max=item.points_max,
            applies_to_role=None,
            combination_hint=None,
            excerpt=item.text,
        )
        for item in accepted
    ], ambiguous


def _pick(
    anchors: dict[str, Any],
    anchor: Candidate,
    field: str,
    options: tuple[Candidate, ...],
    policy: SelectionPolicy,
) -> Candidate | None:
    key = f"{anchor.id}_{field}"
    if not options or _probability(anchors, f"{key}_present") < policy.presence_min:
        return None
    if len(options) == 1:
        return options[0]
    selected = _selected_label(anchors, key, policy)
    return next((option for option in options if option.id == selected), None)


def _collect(options: ActivityOptions) -> tuple[Candidate, ...]:
    fields = tuple(c for choices in options.fields.values() for c in choices)
    return (options.anchor, *fields, *options.sessions, *options.attendance, *options.drl)


def _session_label(candidate: Candidate) -> str | None:
    match = re.search(r"\b(?:buổi|session)\s+(?:\d+|sáng|chiều|tối)\b", candidate.text, re.I)
    return match[0] if match else None


def _attendance(
    options: ActivityOptions, answers: dict[str, Any], policy: SelectionPolicy
) -> AttendanceRequirement:
    prefix = options.anchor.id
    all_required = _probability(answers, f"{prefix}_all_required")
    assigned = _probability(answers, f"{prefix}_assigned_sessions")
    selected = _selected_label(answers, f"{prefix}_attendance", policy)
    if all_required >= policy.presence_min and assigned < policy.presence_min:
        return AttendanceRequirement.ALL_SESSIONS
    if assigned >= policy.presence_min and all_required < policy.presence_min:
        return AttendanceRequirement.SPECIFIC_SESSIONS
    return AttendanceRequirement(selected or "unknown")


def _ambiguities(
    options: ActivityOptions,
    fields: dict[str, Candidate | None],
    attendance: AttendanceRequirement,
    kind: NoticeKind,
) -> list[str]:
    notes = []
    if kind == NoticeKind.NONE:
        schedule = fields["schedule"]
        schedules = options.fields["schedule"]
        if schedules and schedule is None:
            notes.append(f"start: {schedules[0].text}")
        if not any(c.end_value for c in options.sessions) and (
            schedule is None or schedule.end_value is None
        ):
            with_end = next((c for c in schedules if c.end_value is not None), None)
            if with_end:
                notes.append(f"end: {with_end.text}")
    for field in ("organizer", "location", "platform", "deadline", "url"):
        choices = options.fields[field]
        if not choices or fields[field] is not None:
            continue
        if field == "location" and not any(c.role == "labelled" for c in choices):
            continue
        activity_field = {
            "deadline": "registration_deadline",
            "platform": "location",
            "url": "registration_url",
        }.get(field, field)
        notes.append(f"{activity_field}: {choices[0].text}")
    if attendance == AttendanceRequirement.UNKNOWN and options.sessions and options.attendance:
        notes.append(f"attendance_requirement: {options.attendance[0].text}")
    return notes


def _activity(
    choices: ActivityOptions,
    answers: dict[str, Any],
    policy: SelectionPolicy,
) -> LLMActivity:
    anchor = choices.anchor
    fields = {
        name: _pick(answers, anchor, name, candidates, policy)
        for name, candidates in choices.fields.items()
    }
    schedule, original = fields["schedule"], fields["original"]
    location, url, deadline = fields["location"], fields["url"], fields["deadline"]
    notice = fields["notice"]
    notice_probability = _probability(answers, f"{anchor.id}_notice_present")
    if notice is None and notice_probability >= policy.presence_min:
        supported = [
            candidate
            for candidate in choices.fields["notice"]
            if _probability(answers, f"{anchor.id}_notice_support_{candidate.id}")
            >= policy.presence_min
        ]
        # Prefer the affirmed statement containing the original schedule, when available.
        notice = next(
            (c for c in supported if original and c.start <= original.start < c.end),
            supported[0] if supported else None,
        )
    title_candidate = fields["name"] or anchor
    title = title_candidate.value or title_candidate.text
    kind = NoticeKind.NONE
    if notice is not None:
        label = _selected_label(answers, f"{anchor.id}_notice_kind", policy)
        kind = NoticeKind.UNCLEAR if label in {None, "none"} else NoticeKind(label)
    elif choices.fields["notice"] and notice_probability > policy.absence_max:
        kind = NoticeKind.UNCLEAR

    # The general schedule and the replacement are separate decisions.
    if kind == NoticeKind.POSTPONED:
        schedule = fields["replacement"]
    elif kind != NoticeKind.NONE:
        schedule = None

    attendance = _attendance(choices, answers, policy)
    format_label = _selected_label(answers, f"{anchor.id}_format", policy)
    activity_format = ActivityFormat(format_label) if format_label in ActivityFormat else None
    summary = f"{title}. Địa điểm {location.value}." if location else title
    organizer, platform = fields["organizer"], fields["platform"]
    explicit_drl, ambiguous_drl = _claims(choices, answers, policy)
    ambiguities = _ambiguities(choices, fields, attendance, kind)
    if ambiguous_drl is not None:
        ambiguities.append(f"explicit_drl: {ambiguous_drl}")
    eligibility, required_evidence = fields["eligibility"], fields["required_evidence"]
    tag = _selected_label(answers, f"{anchor.id}_tag", policy)
    return LLMActivity(
        title=title,
        summary=summary[:400],
        organizer=organizer.value if organizer else None,
        format=activity_format,
        location_text=location.value if location else None,
        campus_hint=None,
        online_platform=platform.value if platform else None,
        overall_start=schedule.value if schedule else None,
        overall_end=schedule.end_value if schedule else None,
        sessions=[
            LLMSession(label=_session_label(c), start=c.value, end=c.end_value, location_text=None)
            for c in choices.sessions
            if kind in {NoticeKind.NONE, NoticeKind.POSTPONED}
            and _probability(answers, f"{anchor.id}_session_{c.id}") >= policy.presence_min
        ],
        attendance_requirement=attendance,
        registration_url=url.value if url else None,
        registration_deadline=deadline.value if deadline else None,
        eligibility=LLMEligibility(
            open_to_all_students=None,
            faculties=[],
            cohorts=[],
            other_conditions=eligibility.value if eligibility else None,
        ),
        roles_offered=[
            role
            for role in _ROLE_OPTIONS
            if _probability(answers, f"{anchor.id}_role_{role.value}") >= policy.presence_min
        ],
        required_evidence=required_evidence.value if required_evidence else None,
        explicit_drl=explicit_drl,
        activity_tags=[ActivityTag(tag)] if tag in ActivityTag else [],
        is_past_event=_probability(answers, f"{anchor.id}_is_recap") >= policy.presence_min,
        is_cancellation_notice=kind != NoticeKind.NONE,
        notice=LLMNotice(
            kind=kind,
            original_start=original.value if original and kind != NoticeKind.NONE else None,
            original_end=original.end_value if original and kind != NoticeKind.NONE else None,
            evidence=notice.text if notice else None,
        ),
        ambiguities=ambiguities,
        field_evidence=LLMFieldEvidence(
            title=title_candidate.text,
            overall_start=schedule.text if schedule else None,
            location_text=location.text if location else None,
        ),
    )


def _try_assist(
    index: CandidateSet,
    options: list[ActivityOptions],
    answers: dict[str, Any],
    system: str,
    announcement: str,
    deadline: float,
    version: str,
    policy: SelectionPolicy,
) -> None:
    """Update one activity and one field when scoped evidence is recoverable."""
    for position, activity in enumerate(options):
        # A notice without a replacement may still state one or more original times.
        if activity.fields["notice"]:
            continue
        for field in ("schedule", "location", "url"):
            current = activity.fields[field]
            missing_clock = (
                field == "schedule" and current and all("T" not in c.value for c in current)
            )
            if current and not missing_clock:
                continue
            window = jev_assist.proposal_window(index, activity.anchor, field)
            remaining = deadline - monotonic()
            if window is None or remaining <= 0:
                continue
            reason = "missing_clock" if missing_clock else "missing_candidate"
            additions = jev_assist.propose(index, activity.anchor, field, window, remaining / 2)
            if missing_clock:
                additions = tuple(c for c in additions if "T" in c.value)
            additions = tuple(
                c
                for c in additions
                if (c.value, c.end_value)
                not in {(existing.value, existing.end_value) for existing in current}
            )
            if not additions:
                logger.info(
                    "Gemini candidate assistance field=%s reason=%s validated=0 outcome=no_candidate",
                    field,
                    reason,
                )
                return
            revised = _options(
                index, activity.anchor, policy.max_candidates_per_field, {field: additions}
            )
            questions = _field_questions(system, revised.anchor, field, revised.fields[field])
            if not questions or deadline <= monotonic():
                logger.info(
                    "Gemini candidate assistance field=%s reason=%s validated=%d outcome=review_skipped",
                    field,
                    reason,
                    len(additions),
                )
                return
            try:
                reviewed = gateway.evaluate_jev(
                    prompt_version=version,
                    state=_state(announcement, _collect(revised)),
                    questions=questions,
                    timeout_seconds=_remaining(deadline),
                )
            except (LLMOutputInvalidError, LLMUnavailableError):
                logger.info(
                    "Gemini candidate assistance field=%s reason=%s validated=%d outcome=review_failed",
                    field,
                    reason,
                    len(additions),
                )
                return
            reviewed_answers = reviewed.value.answers
            accepted = _pick(reviewed_answers, revised.anchor, field, revised.fields[field], policy)
            candidate_selected = accepted in additions
            if candidate_selected:
                options[position] = revised
                answers.update(reviewed_answers)
            logger.info(
                "Gemini candidate assistance field=%s reason=%s validated=%d outcome=%s",
                field,
                reason,
                len(additions),
                "selected" if candidate_selected else "rejected",
            )
            return


def extract(
    source_text: str,
    reference_date: date,
    settings: Settings,
    *,
    truncated: bool,
) -> LLMResult[ExtractionOutputLLM]:
    """Use Jev to classify the notice, identify activities, and assign fields."""
    started = monotonic()
    deadline = started + settings.jev_extraction_timeout_seconds
    version = prompt_version(settings.jev_gemini_assist)
    policy = _policy()
    clean, _ = without_ai_directives(source_text)
    index = build_candidates(clean)
    titles = index.for_kind("title")[: policy.max_titles]
    template_version = (
        _TABLE_TEMPLATE_VERSION
        if any(c.role == "table_row" for c in titles)
        else JEV_EXTRACTION_PROMPT_VERSION
    )
    template = load_prompt(LLMPurpose.EXTRACTION, template_version)
    announcement = render_user(
        template, reference_date=reference_date.isoformat(), content=prompt.provider_evidence(clean)
    )
    questions = {
        "is_activity": _noul(
            template.system,
            "Thông báo có nêu ít nhất một hoạt động sinh viên cụ thể được tổ chức, "
            "đã diễn ra, mở đăng ký hoặc có thay đổi lịch không? Một hoạt động đã được định danh "
            "vẫn được tính khi chi tiết lịch nằm trong tệp hoặc chưa được công bố. "
            "Loại thông báo học vụ, đóng phí hoặc thủ tục nếu không nêu hoạt động cụ thể.",
        )
    }
    questions.update(
        {
            f"title_{item.id}": _noul(
                template.system,
                f"Tiêu đề {_ref(item)} có định danh một hoạt động cụ thể đang được thông báo, "
                "kể cả hoạt động chính bao trùm chương trình, thông báo hủy hoặc thông báo "
                "đăng ký lịch còn thiếu chi tiết không? Loại thủ tục hành chính, tiêu đề rỗng "
                "và tiết mục riêng lẻ chỉ là nội dung của một hoạt động khác.",
            )
            for item in titles
        }
    )
    repeats = _nearby_titles(titles)
    questions.update(
        {
            f"same_{item.id}": _noul(
                template.system,
                f"{_ref(titles[0])} và {_ref(item)} có nhắc lại cùng một hoạt động chính "
                "với tên viết khác nhau không? Trả không nếu là hai đợt, hai hoạt động con, "
                "hai nhóm hoặc hai đăng ký riêng.",
            )
            for item in repeats
        }
    )
    questions["article_intent"] = _choice(
        template.system,
        "Mục đích chính của toàn bài là gì? Một hoạt động được nhắc làm bối cảnh "
        "cho thủ tục, lịch học tín chỉ hoặc tin tuyển vị trí không biến toàn bài thành "
        "thông báo hoạt động. Nếu bài mời sinh viên tham dự một chương trình cụ thể, "
        "chọn event dù đơn vị tổ chức là doanh nghiệp.",
        _INTENT_OPTIONS,
    )
    first = gateway.evaluate_jev(
        prompt_version=version,
        state=_state(announcement, titles),
        questions=questions,
        timeout_seconds=_remaining(deadline),
    )
    classified = first.value.answers
    activity_probability = _probability(classified, "is_activity")
    selected, uncertain_titles = _choose_titles(titles, repeats, classified, policy)
    needs_title_confirmation = False
    if (
        not selected
        and len(titles) == 1
        and _selected_label(classified, "article_intent", policy) == "event"
        and activity_probability > policy.absence_max
        and _probability(classified, f"title_{titles[0].id}") >= policy.choice_min
    ):
        roles = {item.role for item in index.for_activity(titles[0], "schedule")}
        if {"event", "deadline"} <= roles:
            # Allow review when the event and its cutoff have distinct source evidence.
            selected = [titles[0]]
            needs_title_confirmation = True
    intent = classified.get("article_intent")
    label = getattr(intent, "choice", "")
    administrative = label in {"academic_admin", "job_listing", "paperwork_only"} and (
        getattr(intent, "probabilities", {}).get(label, 0.0) >= policy.presence_min
    )
    non_activity = not truncated and (
        administrative or (activity_probability <= policy.absence_max and not selected)
    )
    output = ExtractionOutputLLM(
        is_activity=not non_activity,
        detection_reason=(
            "Nguồn không nêu hoạt động sinh viên cụ thể."
            if non_activity
            else "Nguồn có nội dung cần kiểm tra như thông báo hoạt động."
        ),
        activities=[],
    )
    cache_hit = first.cache_hit
    if not non_activity and 0 < len(selected) <= MAX_ACTIVITIES:
        options = [_options(index, item, policy.max_candidates_per_field) for item in selected]
        second = gateway.evaluate_jev(
            prompt_version=version,
            state=_state(announcement, tuple(c for item in options for c in _collect(item))),
            questions={
                key: question
                for item in options
                for key, question in _questions(template.system, item).items()
            },
            timeout_seconds=_remaining(deadline),
        )
        answers = dict(second.value.answers)
        if settings.jev_gemini_assist and not truncated:
            _try_assist(
                index, options, answers, template.system, announcement, deadline, version, policy
            )
        activities = [_activity(item, answers, policy) for item in options]
        if needs_title_confirmation:
            activity = activities[0]
            activities[0] = activity.model_copy(
                update={"ambiguities": [*activity.ambiguities, f"title: {selected[0].text}"]}
            )
        if any(a.is_cancellation_notice for a in activities) and (
            truncated or len(index.for_kind("title")) > len(titles) or uncertain_titles
        ):
            activities = []
        output = output.model_copy(update={"activities": activities})
        cache_hit = cache_hit and second.cache_hit
    return LLMResult(
        value=output,
        model_id=first.model_id,
        prompt_version=version,
        cache_hit=cache_hit and not settings.jev_gemini_assist,
        latency_ms=int((monotonic() - started) * 1000),
    )
