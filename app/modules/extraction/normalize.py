"""LLM output -> NormalizedActivity (pure).

Owner: M2 | Layer: L2
Private to this module: other modules must not import it (the public entry is `service.normalize`).
Module doc: docs/modules/M02_AI_Extraction.md §7 step 4; spec §6.6.3.

Pipeline per LLM activity: title -> times (dates.py) -> location/campus, URL, eligibility, tags,
explicit ĐRL, field evidence (validate.py) -> regulation check (M4) -> missing fields ->
confidence (confidence.py) -> uncertain fields + needs_user_confirmation (uncertainty.py).
"""

import re
import unicodedata
from datetime import date

from app.contracts.common import FieldWarning, UncertainField
from app.contracts.drl import RegulationDTO
from app.contracts.enums import (
    ActivityField,
    ActivityFormat,
    ActivityTag,
    AttendanceRequirement,
    NoticeKind,
    ParticipantRole,
    UncertaintyCode,
    WarningCode,
)
from app.contracts.extraction import (
    ActivityNotice,
    EligibilityConstraints,
    ExplicitDRLClaim,
    ExtractionOutputLLM,
    LLMActivity,
    LLMExplicitDRL,
    LLMSession,
    NormalizedActivity,
    NormalizedSession,
)
from app.modules.drl import regulation as drl_regulation
from app.modules.extraction import validate
from app.modules.extraction.agenda import find_agenda_day
from app.modules.extraction.confidence import ActivityFacts, confidence_level
from app.modules.extraction.dates import (
    ParsedTime,
    RawSessionTimes,
    local_date,
    normalize_times,
    parse_value,
    source_has_date,
)
from app.modules.extraction.messages import warning
from app.modules.extraction.uncertainty import needs_user_confirmation, uncertain_fields
from app.modules.extraction.vocab import Vocab, default_vocab, match_code

MAX_ACTIVITIES = 5  # spec EXT-01

# Regulation findings (M4 check_explicit_claims) are also listed as warnings.
_REGULATION_WARNINGS = {
    UncertaintyCode.POINTS_OVER_CATEGORY_MAX: WarningCode.POINTS_OVER_CATEGORY_MAX,
    UncertaintyCode.CATEGORY_UNMAPPED: WarningCode.CATEGORY_UNMAPPED,
}
_AMBIGUITY_FIELDS = {
    field.value: field
    for field in (
        ActivityField.START,
        ActivityField.END,
        ActivityField.ATTENDANCE,
        ActivityField.EXPLICIT_DRL,
    )
}
_CANDIDATE_AMBIGUITY_FIELDS = {
    **_AMBIGUITY_FIELDS,
    **{
        field.value: field
        for field in (
            ActivityField.TITLE,
            ActivityField.ORGANIZER,
            ActivityField.LOCATION,
            ActivityField.REGISTRATION_DEADLINE,
            ActivityField.REGISTRATION_URL,
        )
    },
}


def normalize(
    output: ExtractionOutputLLM,
    source_text: str,
    reference_date: date,
    regulation: RegulationDTO | None,
    vocab: Vocab | None = None,
) -> list[NormalizedActivity]:
    """Normalized activities of one LLM output; [] for a non-activity.

    At most 5 activities are kept (each kept one gets `too_many_activities`). An activity without
    a title is skipped; when none is left the caller reports the run as `invalid`.
    """
    activities, _ = normalize_with_warnings(output, source_text, reference_date, regulation, vocab)
    return activities


def normalize_with_warnings(
    output: ExtractionOutputLLM,
    source_text: str,
    reference_date: date,
    regulation: RegulationDTO | None,
    vocab: Vocab | None = None,
    *,
    input_warnings: list[FieldWarning] | None = None,
    include_candidate_ambiguities: bool = False,
) -> tuple[list[NormalizedActivity], list[FieldWarning]]:
    """Normalize activities and collect run warnings, including warnings for skipped items."""
    extra = list(input_warnings or [])
    if not output.is_activity:
        return [], extra
    source_text, url_directive = validate.without_ai_directives(source_text)
    vocab = vocab or default_vocab()
    if len(output.activities) > MAX_ACTIVITIES:
        extra.append(warning(None, WarningCode.TOO_MANY_ACTIVITIES))
    run_warnings = extra.copy()
    result = []
    selected = output.activities[:MAX_ACTIVITIES]
    titles = [validate.clean_text(llm.title) for llm in selected]
    for index, llm in enumerate(selected):
        activity = normalize_activity(
            llm,
            source_text,
            reference_date,
            regulation,
            vocab,
            extra,
            url_directive=url_directive,
            include_candidate_ambiguities=include_candidate_ambiguities,
            sibling_titles=tuple(title for i, title in enumerate(titles) if i != index and title),
        )
        if activity is None:
            run_warnings.append(warning(ActivityField.TITLE, WarningCode.TITLE_MISSING))
        else:
            result.append(activity)
            run_warnings.extend(activity.warnings)
    return result, list(dict.fromkeys(run_warnings))


def _comparable(text: str) -> str:
    """NFC, case-folded, whitespace collapsed (same comparison basis as the guardrails)."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip().casefold()


def _number_in(value: float, text: str) -> bool:
    """True when `value` is written in `text` ("5", "2.5" or "2,5").

    >>> _number_in(5.0, "cộng 5 điểm"), _number_in(2.5, "tối đa 2,5 điểm"), _number_in(5.0, "cộng 50 điểm")
    (True, True, False)
    """
    written = f"{value:g}"
    numbers = {n.replace(",", ".") for n in re.findall(r"\d+(?:[.,]\d+)?", text)}
    return written in numbers


def _ambiguity_warnings(
    notes: list[str], source_text: str, *, include_candidate_ambiguities: bool
) -> list[FieldWarning]:
    """Accept an ambiguity only for a supported field with a literal source excerpt."""
    if not notes:
        return []
    source = _comparable(source_text)
    warnings: list[FieldWarning] = []
    fields = _CANDIDATE_AMBIGUITY_FIELDS if include_candidate_ambiguities else _AMBIGUITY_FIELDS
    for note in notes:
        name, _, excerpt = note.partition(":")
        field = fields.get(name.strip())
        quote = _comparable(excerpt)
        if field is not None and quote and quote in source:
            warnings.append(warning(field, WarningCode.CONTRADICTORY_VALUES))
    return warnings


def _claims(
    items: list[LLMExplicitDRL], source_text: str
) -> tuple[list[ExplicitDRLClaim], list[FieldWarning]]:
    """Explicit ĐRL claims (M02 §7 step 4.7), stricter than other evidence because points matter.

    - The excerpt must appear in the source exactly (ignoring case and spaces); the fuzzy match
      used for other fields would accept an injected "cộng 50 điểm" when the text says "cộng 5
      điểm" and "50" appears elsewhere (spec S8). Not found -> claim dropped + `excerpt_not_found`.
    - Each point value must be written in the excerpt, else both values -> None + `points_invalid`.
    """
    claims: list[ExplicitDRLClaim] = []
    warnings: list[FieldWarning] = []
    roles = {r.value for r in ParticipantRole}
    source = _comparable(source_text)
    for item in items:
        excerpt = validate.clean_text(item.excerpt)
        if excerpt is None or _comparable(excerpt) not in source:
            warnings.append(warning(ActivityField.EXPLICIT_DRL, WarningCode.EXCERPT_NOT_FOUND))
            continue
        points_min, points_max, point_warnings = validate.check_points(
            item.points_min, item.points_max
        )
        if any(p is not None and not _number_in(p, excerpt) for p in (points_min, points_max)):
            points_min, points_max = None, None
            point_warnings = [warning(ActivityField.EXPLICIT_DRL, WarningCode.POINTS_INVALID)]
        warnings.extend(point_warnings)
        role = validate.clean_text(item.applies_to_role)
        claims.append(
            ExplicitDRLClaim(
                category_text=validate.clean_text(item.category_text),
                points_text=validate.clean_text(item.points_text) or excerpt,
                points_min=points_min,
                points_max=points_max,
                applies_to_role=ParticipantRole(role) if role in roles else None,
                combination_hint=item.combination_hint,
                excerpt=excerpt,
            )
        )
    return claims, warnings


def _regulation_check(
    regulation: RegulationDTO | None, claims: list[ExplicitDRLClaim]
) -> tuple[list[UncertainField], list[FieldWarning]]:
    """M4's check of explicit claims against the active regulation; nothing without a regulation."""
    if regulation is None or not claims:
        return [], []
    found = drl_regulation.check_explicit_claims(regulation, claims)
    warnings = [
        warning(ActivityField.EXPLICIT_DRL, _REGULATION_WARNINGS[u.code])
        for u in found
        if u.code in _REGULATION_WARNINGS
    ]
    return found, warnings


def _notice_date(
    value: str | None,
    source_text: str,
    reference_date: date,
    warnings: list[FieldWarning],
    *,
    end: bool = False,
) -> ParsedTime | None:
    parsed = parse_value(value, reference_date, end_of_day=end)
    if parsed is None and value and value.strip():
        warnings.append(warning(ActivityField.STATUS, WarningCode.DATE_UNPARSEABLE))
    if parsed is not None and not source_has_date(parsed, source_text):
        warnings.append(warning(ActivityField.STATUS, WarningCode.CONTRADICTORY_VALUES))
        return None
    if (
        parsed is not None
        and parsed.has_time
        and value
        and not validate.source_has_clock(value, source_text)
    ):
        warnings.append(warning(ActivityField.STATUS, WarningCode.CONTRADICTORY_VALUES))
        return parse_value(value.partition("T")[0], reference_date, end_of_day=end)
    return parsed


def _normalize_notice(
    llm: LLMActivity,
    title: str,
    sibling_titles: tuple[str, ...],
    source_text: str,
    reference_date: date,
    warnings: list[FieldWarning],
) -> ActivityNotice:
    """Reconcile the legacy flag and accept original dates only with source evidence."""
    raw = llm.notice
    kind = raw.kind
    contradiction = warning(ActivityField.STATUS, WarningCode.CONTRADICTORY_VALUES)
    if llm.is_cancellation_notice != (kind != NoticeKind.NONE) or kind == NoticeKind.UNCLEAR:
        kind = NoticeKind.UNCLEAR
        warnings.append(contradiction)
    if raw.kind == NoticeKind.NONE:
        if kind == NoticeKind.NONE and (raw.original_start or raw.original_end or raw.evidence):
            warnings.append(contradiction)
        return ActivityNotice(kind=kind)

    evidence = (raw.evidence or "").strip()
    if not evidence or evidence not in source_text:
        warnings.append(warning(ActivityField.STATUS, WarningCode.EXCERPT_NOT_FOUND))
        return ActivityNotice(kind=NoticeKind.UNCLEAR)
    if not validate.source_has_title(title, evidence) and any(
        sibling != title and validate.source_has_title(sibling, evidence)
        for sibling in sibling_titles
    ):
        warnings.append(contradiction)
        return ActivityNotice(kind=NoticeKind.UNCLEAR)

    start = _notice_date(raw.original_start, source_text, reference_date, warnings)
    end = _notice_date(raw.original_end, source_text, reference_date, warnings, end=True)
    if any(field is not None and field.year_inferred for field in (start, end)):
        warnings.append(warning(ActivityField.STATUS, WarningCode.YEAR_INFERRED))
    if start and end and end.at < start.at:
        warnings.append(contradiction)
        end = None
    return ActivityNotice(
        kind=kind,
        original_start_at=start.at if start else None,
        original_start_has_time=start.has_time if start else False,
        original_end_at=end.at if end else None,
        evidence=evidence,
    )


def _repeats_original_date(
    value: str | None, original: str | None, reference_date: date, *, end: bool = False
) -> bool:
    """A copy of an old bound cannot establish a replacement schedule."""
    old = parse_value(original, reference_date, end_of_day=end)
    current = parse_value(value, reference_date, end_of_day=end)
    if old is None or current is None:
        return False
    if not current.has_time:
        return local_date(current.at) == local_date(old.at)
    return current.at == old.at


def _current_schedule(
    llm: LLMActivity,
    notice: ActivityNotice,
    source_text: str,
    reference_date: date,
    warnings: list[FieldWarning],
) -> tuple[str | None, str | None, list[LLMSession]]:
    """Keep the announced current schedule, excluding stale copies on postponement."""
    start, end, sessions = llm.overall_start, llm.overall_end, llm.sessions
    if notice.kind == NoticeKind.NONE:
        return start, end, sessions
    if llm.notice.kind != NoticeKind.POSTPONED or notice.evidence is None:
        return None, None, []

    def old_start(value: str | None) -> bool:
        if _repeats_original_date(value, llm.notice.original_start, reference_date):
            return True
        parsed = parse_value(value, reference_date)
        first, last = notice.original_start_at, notice.original_end_at
        return bool(
            parsed
            and first
            and last
            and local_date(first) < local_date(last)
            and local_date(first) <= local_date(parsed.at) <= local_date(last)
        )

    def old_end(value: str | None) -> bool:
        return _repeats_original_date(value, llm.notice.original_end, reference_date, end=True)

    def confirmed(value: str | None, *, end_of_day: bool = False) -> bool:
        parsed = parse_value(value, reference_date, end_of_day=end_of_day)
        return (
            parsed is not None
            and source_has_date(parsed, source_text)
            and (
                not parsed.has_time
                or (value is not None and validate.source_has_clock(value, source_text))
            )
        )

    new_start = start if confirmed(start) and not old_start(start) else None
    new_end = end if confirmed(end, end_of_day=True) and not old_end(end) else None
    new_sessions = []
    for session in sessions:
        if not confirmed(session.start) or old_start(session.start):
            continue
        if session.end and (not confirmed(session.end, end_of_day=True) or old_end(session.end)):
            session = session.model_copy(update={"end": None})
        new_sessions.append(session)
    if (start, end, sessions) != (new_start, new_end, new_sessions):
        warnings.append(warning(ActivityField.STATUS, WarningCode.CONTRADICTORY_VALUES))
    if new_start is None and not new_sessions:
        return None, None, []
    return new_start, new_end, new_sessions


def normalize_activity(
    llm: LLMActivity,
    source_text: str,
    reference_date: date,
    regulation: RegulationDTO | None,
    vocab: Vocab,
    extra_warnings: list[FieldWarning] | None = None,
    *,
    url_directive: bool = False,
    include_candidate_ambiguities: bool = False,
    sibling_titles: tuple[str, ...] = (),
) -> NormalizedActivity | None:
    """One `NormalizedActivity`, or None when the LLM gave no title."""
    title = validate.clean_text(llm.title)
    if title is None:
        return None
    warnings = list(extra_warnings or [])
    warnings.extend(
        _ambiguity_warnings(
            llm.ambiguities,
            source_text,
            include_candidate_ambiguities=include_candidate_ambiguities,
        )
    )
    attendance = llm.attendance_requirement
    if any(w.field == ActivityField.ATTENDANCE for w in warnings):
        attendance = AttendanceRequirement.UNKNOWN
    elif attendance == AttendanceRequirement.UNKNOWN and len(llm.sessions) >= 2:
        labels = [session.label for session in llm.sessions if session.label]
        if validate.source_assigns_session_groups(labels, source_text):
            warnings.append(warning(ActivityField.ATTENDANCE, WarningCode.CONTRADICTORY_VALUES))

    notice = _normalize_notice(llm, title, sibling_titles, source_text, reference_date, warnings)
    start, end, current_sessions = _current_schedule(
        llm, notice, source_text, reference_date, warnings
    )
    parsed_start = parse_value(start, reference_date)
    agenda_day = (
        find_agenda_day(title, parsed_start, source_text)
        if sibling_titles and notice.kind == NoticeKind.NONE and parsed_start is not None
        else None
    )
    if agenda_day and parsed_start and not parsed_start.has_time and not current_sessions and end:
        parsed_end = parse_value(end, reference_date, end_of_day=True)
        if parsed_end and not agenda_day.supports_end(parsed_start, parsed_end, end):
            end = None
            warnings.append(warning(ActivityField.END, WarningCode.CONTRADICTORY_VALUES))
    times = normalize_times(
        start,
        end,
        [RawSessionTimes(s.start, s.end) for s in current_sessions],
        llm.registration_deadline,
        reference_date,
    )
    warnings.extend(times.warnings)
    for field, clock in (
        (ActivityField.START, start),
        (ActivityField.END, end),
    ):
        if clock and "T" in clock and not validate.source_has_clock(clock, source_text):
            warnings.append(warning(field, WarningCode.CONTRADICTORY_VALUES))
    if times.start_at is None and times.end_at is not None:
        warnings.append(warning(ActivityField.END, WarningCode.CONTRADICTORY_VALUES))
    sessions = [
        NormalizedSession(
            label=validate.clean_text(raw.label),
            start_at=t.start_at,
            start_has_time=t.start_has_time,
            end_at=t.end_at,
            location_text=validate.clean_text(raw.location_text),
            campus_code=match_code(raw.location_text, vocab.campuses),
        )
        for raw, t in zip(current_sessions, times.sessions, strict=True)
    ]

    location_text = validate.clean_text(llm.location_text)
    online_platform = validate.clean_text(llm.online_platform)
    campus_code, campus_warnings = validate.map_campus(
        llm.campus_hint, location_text, llm.format, vocab
    )
    warnings.extend(campus_warnings)
    location_evidence = llm.field_evidence.location_text
    if (
        agenda_day
        and parsed_start
        and llm.format == ActivityFormat.OFFLINE
        and not current_sessions
        and not (campus_code or location_text or validate.clean_text(llm.campus_hint))
        and (shared_campus := agenda_day.shared_campus(parsed_start, vocab))
    ):
        campus_code, location_evidence = shared_campus

    registration_url, url_warnings = validate.registration_link(
        llm.registration_url, source_text, url_directive
    )
    warnings.extend(url_warnings)

    faculty_codes, unmapped, faculty_warnings = validate.map_faculties(
        llm.eligibility.faculties, vocab
    )
    warnings.extend(faculty_warnings)
    eligibility = EligibilityConstraints(
        open_to_all_students=llm.eligibility.open_to_all_students,
        faculty_codes=faculty_codes,
        unmapped_faculties=unmapped,
        cohorts=validate.normalize_cohorts(llm.eligibility.cohorts),
        other_conditions=validate.clean_text(llm.eligibility.other_conditions),
    )

    tag_values, tag_warnings = validate.filter_tags([t.value for t in llm.activity_tags], vocab)
    warnings.extend(tag_warnings)

    claims, claim_warnings = _claims(llm.explicit_drl, source_text)
    warnings.extend(claim_warnings)
    regulation_uncertain, regulation_warnings = _regulation_check(regulation, claims)
    warnings.extend(regulation_warnings)

    evidence, evidence_warnings = validate.verify_field_evidence(
        {
            ActivityField.TITLE: llm.field_evidence.title,
            ActivityField.START: llm.field_evidence.overall_start
            if notice.kind == NoticeKind.NONE or times.start_at is not None
            else None,
            ActivityField.LOCATION: location_evidence,
        },
        source_text,
    )
    warnings.extend(evidence_warnings)
    if ActivityField.TITLE in evidence and not validate.source_has_title(title, source_text):
        warnings.append(warning(ActivityField.TITLE, WarningCode.CONTRADICTORY_VALUES))

    year_inferred = times.year_inferred or any(
        w.field == ActivityField.STATUS and w.code == WarningCode.YEAR_INFERRED for w in warnings
    )
    facts = ActivityFacts(
        has_title=True,
        start_date_known=times.start_at is not None,
        start_has_time=times.start_has_time,
        format=llm.format,
        location_known=location_text is not None or campus_code is not None,
        year_inferred=year_inferred,
        has_registration_deadline=times.registration_deadline is not None,
    )
    summary = validate.truncate_summary(llm.summary)
    organizer = validate.clean_text(llm.organizer)
    missing = [
        name
        for name, absent in (
            (ActivityField.SUMMARY, summary is None),
            (ActivityField.ORGANIZER, organizer is None),
            (ActivityField.FORMAT, llm.format is None),
            (ActivityField.LOCATION, facts.location_needed and not facts.location_known),
            (ActivityField.START, times.start_at is None),
            (ActivityField.END, times.end_at is None),
            (ActivityField.REGISTRATION_DEADLINE, times.registration_deadline is None),
            (ActivityField.REGISTRATION_URL, registration_url is None),
        )
        if absent
    ]
    confidence = confidence_level(facts, warnings)
    uncertain = uncertain_fields(facts, warnings, regulation_uncertain)

    return NormalizedActivity(
        title=title,
        summary=summary,
        organizer=organizer,
        format=llm.format,
        location_text=location_text,
        campus_code=campus_code,
        online_platform=online_platform,
        start_at=times.start_at,
        start_has_time=times.start_has_time,
        end_at=times.end_at,
        sessions=sessions,
        attendance_requirement=attendance,
        registration_url=registration_url,
        registration_deadline=times.registration_deadline,
        eligibility=eligibility,
        roles_offered=list(dict.fromkeys(llm.roles_offered)),
        required_evidence=validate.clean_text(llm.required_evidence),
        tags=[ActivityTag(t) for t in tag_values],
        explicit_drl=claims,
        is_past_event=llm.is_past_event,
        is_cancellation_notice=notice.kind != NoticeKind.NONE,
        notice=notice,
        year_inferred=year_inferred,
        confidence_level=confidence,
        missing_fields=missing,
        warnings=warnings,
        uncertain_fields=uncertain,
        needs_user_confirmation=needs_user_confirmation(confidence, uncertain),
        field_evidence=evidence,
    )
