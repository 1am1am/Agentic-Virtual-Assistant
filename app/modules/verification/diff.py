"""Pure word/token diff helpers for duplicate comparison and conflict screens.

Owner: M9 | Layer: L5 | Private to verification module.
Produces structured plain-text segments so Jinja autoescape stays enabled (never `|safe`).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

from app.contracts.activity import ActivityDTO, FieldConflict
from app.contracts.enums import ActivityField
from app.web.filters import campus_label, vn_datetime

_TOKEN_RE = re.compile(r"\s+|\w+|[^\s\w]", re.UNICODE)

DEFAULT_EXCERPT_LIMIT = 240
DEFAULT_EXCERPT_CONTEXT = 80


@dataclass(frozen=True)
class DiffSegment:
    """One contiguous run of plain text with a flag indicating whether it differs."""

    text: str
    changed: bool


@dataclass(frozen=True)
class DiffPair:
    """Word-level diff for an existing/new pair with optional excerpt for long text."""

    left_full: tuple[DiffSegment, ...]
    right_full: tuple[DiffSegment, ...]
    left_excerpt: tuple[DiffSegment, ...]
    right_excerpt: tuple[DiffSegment, ...]
    has_diff: bool
    truncated: bool


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text)


def _coalesce_segments(raw: Sequence[DiffSegment]) -> tuple[DiffSegment, ...]:
    """Merge adjacent segments with the same flag and trim whitespace off highlight edges."""
    merged: list[DiffSegment] = []
    for seg in raw:
        if not seg.text:
            continue
        if merged and merged[-1].changed == seg.changed:
            merged[-1] = DiffSegment(merged[-1].text + seg.text, seg.changed)
        else:
            merged.append(seg)

    cleaned: list[DiffSegment] = []
    for seg in merged:
        if not seg.changed:
            cleaned.append(seg)
            continue
        stripped = seg.text.strip()
        if not stripped:
            cleaned.append(DiffSegment(seg.text, False))
            continue
        lead_len = len(seg.text) - len(seg.text.lstrip())
        trail_len = len(seg.text) - len(seg.text.rstrip())
        if lead_len:
            cleaned.append(DiffSegment(seg.text[:lead_len], False))
        core_end = len(seg.text) - trail_len if trail_len else len(seg.text)
        cleaned.append(DiffSegment(seg.text[lead_len:core_end], True))
        if trail_len:
            cleaned.append(DiffSegment(seg.text[core_end:], False))

    final: list[DiffSegment] = []
    for seg in cleaned:
        if not seg.text:
            continue
        if final and final[-1].changed == seg.changed:
            final[-1] = DiffSegment(final[-1].text + seg.text, seg.changed)
        else:
            final.append(seg)
    return tuple(final)


def _slice_segments(
    segments: Sequence[DiffSegment],
    start: int,
    end: int,
) -> tuple[DiffSegment, ...]:
    """Extract character slice `[start, end)` from segments, adding `…` markers when clipped."""
    total_len = sum(len(s.text) for s in segments)
    start = max(0, min(start, total_len))
    end = max(start, min(end, total_len))

    sliced: list[DiffSegment] = []
    if start > 0:
        sliced.append(DiffSegment("…", False))
    pos = 0
    for seg in segments:
        seg_end = pos + len(seg.text)
        if seg_end > start and pos < end:
            sub_start = max(0, start - pos)
            sub_end = min(len(seg.text), end - pos)
            sliced.append(DiffSegment(seg.text[sub_start:sub_end], seg.changed))
        pos = seg_end
    if end < total_len:
        sliced.append(DiffSegment("…", False))
    return _coalesce_segments(sliced)


def _build_excerpt(
    segments: Sequence[DiffSegment],
    *,
    limit: int,
    context: int,
) -> tuple[tuple[DiffSegment, ...], bool]:
    """Focus a long text excerpt around its changed span(s); returns `(excerpt, was_truncated)`."""
    full_text = "".join(s.text for s in segments)
    if len(full_text) <= limit:
        return tuple(segments), False

    first_change_start: int | None = None
    last_change_end: int | None = None
    pos = 0
    for seg in segments:
        seg_end = pos + len(seg.text)
        if seg.changed:
            if first_change_start is None:
                first_change_start = pos
            last_change_end = seg_end
        pos = seg_end

    if first_change_start is None or last_change_end is None:
        return _slice_segments(segments, 0, limit), True

    window_start = max(0, first_change_start - context)
    window_end = min(len(full_text), max(last_change_end + context, window_start + limit))
    if window_end - window_start > limit + context:
        window_end = min(len(full_text), window_start + limit)

    # Snap window edges to whitespace so words are not split mid-word.
    if window_start > 0:
        space_idx = full_text.find(" ", window_start, first_change_start)
        if space_idx != -1 and space_idx - window_start <= 20:
            window_start = space_idx + 1
    if window_end < len(full_text):
        space_idx = full_text.rfind(
            " ", last_change_end if last_change_end < window_end else window_start, window_end
        )
        if space_idx != -1 and window_end - space_idx <= 20:
            window_end = space_idx

    return _slice_segments(segments, window_start, window_end), True


def build_diff_pair(
    left: str,
    right: str,
    *,
    excerpt_limit: int | None = None,
    excerpt_context: int = DEFAULT_EXCERPT_CONTEXT,
) -> DiffPair:
    """[pure] Highlight token-level differences between `left` (existing) and `right` (new).

    >>> pair = build_diff_pair("Hội thảo AI", "Hội thảo AI kiểm tự động")
    >>> pair.has_diff
    True
    >>> [(s.text, s.changed) for s in pair.right_full]
    [('Hội thảo AI ', False), ('kiểm tự động', True)]
    """
    left_str = left or ""
    right_str = right or ""
    if left_str == right_str:
        same_seg = (DiffSegment(left_str, False),) if left_str else ()
        if excerpt_limit is not None and len(left_str) > excerpt_limit:
            ex, trunc = _build_excerpt(same_seg, limit=excerpt_limit, context=excerpt_context)
            return DiffPair(
                left_full=same_seg,
                right_full=same_seg,
                left_excerpt=ex,
                right_excerpt=ex,
                has_diff=False,
                truncated=trunc,
            )
        return DiffPair(
            left_full=same_seg,
            right_full=same_seg,
            left_excerpt=same_seg,
            right_excerpt=same_seg,
            has_diff=False,
            truncated=False,
        )

    left_tokens = _tokenize(left_str)
    right_tokens = _tokenize(right_str)
    matcher = SequenceMatcher(None, left_tokens, right_tokens, autojunk=False)

    left_raw: list[DiffSegment] = []
    right_raw: list[DiffSegment] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            left_raw.append(DiffSegment("".join(left_tokens[i1:i2]), False))
            right_raw.append(DiffSegment("".join(right_tokens[j1:j2]), False))
        elif tag == "replace":
            left_raw.append(DiffSegment("".join(left_tokens[i1:i2]), True))
            right_raw.append(DiffSegment("".join(right_tokens[j1:j2]), True))
        elif tag == "delete":
            left_raw.append(DiffSegment("".join(left_tokens[i1:i2]), True))
        elif tag == "insert":
            right_raw.append(DiffSegment("".join(right_tokens[j1:j2]), True))

    left_full = _coalesce_segments(left_raw)
    right_full = _coalesce_segments(right_raw)
    has_diff = any(s.changed for s in left_full) or any(s.changed for s in right_full)

    if excerpt_limit is not None:
        left_ex, left_trunc = _build_excerpt(
            left_full, limit=excerpt_limit, context=excerpt_context
        )
        right_ex, right_trunc = _build_excerpt(
            right_full, limit=excerpt_limit, context=excerpt_context
        )
        return DiffPair(
            left_full=left_full,
            right_full=right_full,
            left_excerpt=left_ex,
            right_excerpt=right_ex,
            has_diff=has_diff,
            truncated=left_trunc or right_trunc,
        )

    return DiffPair(
        left_full=left_full,
        right_full=right_full,
        left_excerpt=left_full,
        right_excerpt=right_full,
        has_diff=has_diff,
        truncated=False,
    )


def format_activity_schedule(activity: ActivityDTO) -> str:
    """[pure] Format an activity's primary schedule line (and sessions if present) in VN time."""
    base = vn_datetime(
        activity.start_at,
        activity.end_at,
        has_time=activity.start_has_time,
        year_inferred=activity.year_inferred,
    )
    if not base:
        base = "Chưa rõ thời gian"
    elif activity.start_at is not None and not activity.start_has_time:
        base = f"{base} · Chưa rõ giờ"

    if not activity.sessions:
        return base

    session_parts: list[str] = []
    for idx, session in enumerate(activity.sessions, 1):
        label = session.label or f"Buổi {idx}"
        when = vn_datetime(
            session.start_at,
            session.end_at,
            has_time=session.start_has_time,
        )
        when_str = when or "Chưa rõ thời gian"
        loc = f" ({session.location_text})" if session.location_text else ""
        session_parts.append(f"{label}: {when_str}{loc}")
    return f"{base} | " + "; ".join(session_parts)


def format_activity_location(activity: ActivityDTO) -> str:
    """[pure] Format an activity's location/campus/platform display line."""
    parts: list[str] = []
    if activity.location_text:
        parts.append(activity.location_text)
    if activity.campus_code:
        campus_vi = campus_label(activity.campus_code) or activity.campus_code
        if not activity.location_text or campus_vi.lower() not in activity.location_text.lower():
            parts.append(campus_vi)
    if activity.online_platform:
        parts.append(activity.online_platform)
    return " · ".join(parts) if parts else "Chưa rõ"


def build_duplicate_comparison_diffs(
    existing: ActivityDTO,
    incoming: ActivityDTO,
) -> dict[str, DiffPair]:
    """[pure] Build side-by-side diff pairs for the duplicate comparison step.

    Titles are always shown in full (never truncated). Long summaries show a focused excerpt
    around the differing span with a full-text toggle.
    """
    diffs: dict[str, DiffPair] = {
        "title": build_diff_pair(existing.title, incoming.title, excerpt_limit=None),
        "organizer": build_diff_pair(
            existing.organizer or "Chưa rõ",
            incoming.organizer or "Chưa rõ",
            excerpt_limit=None,
        ),
        "schedule": build_diff_pair(
            format_activity_schedule(existing),
            format_activity_schedule(incoming),
            excerpt_limit=None,
        ),
        "location": build_diff_pair(
            format_activity_location(existing),
            format_activity_location(incoming),
            excerpt_limit=None,
        ),
    }
    if existing.summary or incoming.summary:
        diffs["summary"] = build_diff_pair(
            existing.summary or "Chưa có mô tả",
            incoming.summary or "Chưa có mô tả",
            excerpt_limit=DEFAULT_EXCERPT_LIMIT,
        )
    return diffs


def build_conflict_diffs(conflicts: Sequence[FieldConflict]) -> dict[str, DiffPair]:
    """[pure] Build diff pairs for each M6 `FieldConflict`, keeping titles full and excerpting long descriptions."""
    result: dict[str, DiffPair] = {}
    for conflict in conflicts:
        key = conflict.field.value
        limit = None if conflict.field == ActivityField.TITLE else DEFAULT_EXCERPT_LIMIT
        result[key] = build_diff_pair(
            conflict.existing_display_vi,
            conflict.new_display_vi,
            excerpt_limit=limit,
        )
    return result
