"""Pure moderation policy loader and status decision logic (Plan 4A).

Owner: M9, M6 | Layer: L4 | Status: implemented (Plan 4A)
Private to this module: other modules import only `app.modules.moderation.service`.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

import yaml

from app.contracts.activity import ActivityDTO
from app.contracts.enums import ActivityStatus

ModerationMode = Literal["open", "admin_review", "hybrid"]
VALID_MODERATION_MODES: frozenset[str] = frozenset({"open", "admin_review", "hybrid"})

DEFAULT_POLICY_PATH = Path(__file__).resolve().parents[3] / "data" / "config" / "moderation.yaml"

_FACEBOOK_HOSTS = frozenset(
    {
        "facebook.com",
        "www.facebook.com",
        "m.facebook.com",
        "fb.com",
        "www.fb.com",
        "mbasic.facebook.com",
    }
)


@dataclass(frozen=True)
class ModerationPolicy:
    """Configuration loaded from ``data/config/moderation.yaml``."""

    mode: ModerationMode = "admin_review"
    auto_approve_min_independent_sources: int | None = 2
    min_account_age_hours: int = 24
    escalate_after_reports: int = 2
    trusted_sources: tuple[str, ...] = ()
    per_source_mode: Mapping[str, ModerationMode] = field(default_factory=dict)


@dataclass(frozen=True)
class SourceContribution:
    """One submission/source linked to an activity for independent-source & trust evaluation."""

    submitted_by: UUID | None = None
    submitter_email: str | None = None
    submitter_created_at: datetime | None = None
    page_id: str | None = None
    source_kind: str | None = None
    url: str | None = None


@dataclass(frozen=True)
class ModerationActivityContext:
    """Minimal activity snapshot accepted by pure ``decide_status``."""

    status: ActivityStatus
    source_kind: str | None = None
    source_identifiers: tuple[str, ...] = ()


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def detect_source_kind(input_type: str | None, url: str | None) -> str:
    """Classify a submission source into ``facebook``, ``url``, ``poster``, or ``text``."""
    if input_type and input_type.strip().casefold() == "facebook":
        return "facebook"
    if url:
        host = (urlsplit(url).hostname or "").strip().casefold()
        if host in _FACEBOOK_HOSTS or host.endswith(".facebook.com"):
            return "facebook"
    cleaned = (input_type or "text").strip().casefold()
    if cleaned in {"text", "url", "poster", "facebook"}:
        return cleaned
    return "text"


def load_moderation_policy(path: Path | None = None) -> ModerationPolicy:
    """Load and validate ``data/config/moderation.yaml`` (honors ``MODERATION_MODE`` when ``path`` is None)."""
    target = path if path is not None else DEFAULT_POLICY_PATH
    env_mode = os.environ.get("MODERATION_MODE", "").strip().lower() if path is None else ""
    if not target.exists():
        if env_mode:
            if env_mode not in VALID_MODERATION_MODES:
                raise ValueError(f"Invalid moderation mode: {env_mode!r}")
            return ModerationPolicy(mode=env_mode)  # type: ignore[arg-type]
        return ModerationPolicy()
    raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, Mapping):
        raise ValueError("moderation.yaml must contain a YAML mapping")

    mode_raw = env_mode or str(raw.get("mode", "admin_review")).strip()
    if mode_raw not in VALID_MODERATION_MODES:
        raise ValueError(f"Invalid moderation mode: {mode_raw!r}")
    mode: ModerationMode = mode_raw  # type: ignore[assignment]

    min_sources_raw = raw.get("auto_approve_min_independent_sources", 2)
    if min_sources_raw is None:
        min_sources: int | None = None
    elif (
        isinstance(min_sources_raw, bool)
        or not isinstance(min_sources_raw, int)
        or min_sources_raw < 1
    ):
        raise ValueError("auto_approve_min_independent_sources must be a positive int or null")
    else:
        min_sources = min_sources_raw

    age_raw = raw.get("min_account_age_hours", 24)
    if isinstance(age_raw, bool) or not isinstance(age_raw, int) or age_raw < 0:
        raise ValueError("min_account_age_hours must be a non-negative int")

    reports_raw = raw.get("escalate_after_reports", 2)
    if isinstance(reports_raw, bool) or not isinstance(reports_raw, int) or reports_raw < 1:
        raise ValueError("escalate_after_reports must be a positive int")

    trusted_raw = raw.get("trusted_sources") or []
    if not isinstance(trusted_raw, list):
        raise ValueError("trusted_sources must be a list of strings")
    trusted = tuple(str(item).strip() for item in trusted_raw if str(item).strip())

    per_source_raw = raw.get("per_source_mode") or {}
    if not isinstance(per_source_raw, Mapping):
        raise ValueError("per_source_mode must be a mapping")
    per_source: dict[str, ModerationMode] = {}
    for key, val in per_source_raw.items():
        val_str = str(val).strip()
        if val_str not in VALID_MODERATION_MODES:
            raise ValueError(f"Invalid per_source_mode value for {key!r}: {val_str!r}")
        per_source[str(key).strip().casefold()] = val_str  # type: ignore[assignment]

    return ModerationPolicy(
        mode=mode,
        auto_approve_min_independent_sources=min_sources,
        min_account_age_hours=age_raw,
        escalate_after_reports=reports_raw,
        trusted_sources=trusted,
        per_source_mode=per_source,
    )


def effective_mode(policy: ModerationPolicy, source_kind: str | None) -> ModerationMode:
    """Return per-source override mode when configured, else the global ``policy.mode``."""
    if source_kind:
        key = source_kind.strip().casefold()
        if key in policy.per_source_mode:
            return policy.per_source_mode[key]
    return policy.mode


def count_independent_sources(
    sources: Sequence[SourceContribution],
    *,
    min_account_age_hours: int,
    now: datetime,
) -> int:
    """[pure] Count distinct eligible sources (distinct aged users or distinct page_ids).

    - Same user submitting multiple times counts as 1.
    - Same page reposting counts as 1.
    - Accounts younger than ``min_account_age_hours`` are excluded.
    """
    now_utc = _as_utc(now)
    min_age = timedelta(hours=max(0, min_account_age_hours))
    keys: set[tuple[str, str]] = set()
    for src in sources:
        if src.page_id and src.page_id.strip():
            keys.add(("page", src.page_id.strip().casefold()))
            continue
        if src.submitted_by is None:
            continue
        if min_age > timedelta(0):
            if src.submitter_created_at is None:
                continue
            created_utc = _as_utc(src.submitter_created_at)
            if (now_utc - created_utc) < min_age:
                continue
        keys.add(("user", str(src.submitted_by)))
    return len(keys)


def is_trusted_source(
    policy: ModerationPolicy,
    sources: Sequence[SourceContribution],
    extra_identifiers: Sequence[str] = (),
) -> bool:
    """[pure] True when any source identifier matches ``policy.trusted_sources`` (case-insensitive)."""
    if not policy.trusted_sources:
        return False
    trusted_norm = {item.strip().casefold() for item in policy.trusted_sources if item.strip()}
    if not trusted_norm:
        return False

    candidates: list[str] = [item for item in extra_identifiers if item]
    for src in sources:
        if src.page_id:
            candidates.append(src.page_id)
        if src.submitter_email:
            candidates.append(src.submitter_email)
        if src.url:
            candidates.append(src.url)
            host = urlsplit(src.url).hostname
            if host:
                candidates.append(host)
    return any(cand.strip().casefold() in trusted_norm for cand in candidates)


def decide_status(
    policy: ModerationPolicy,
    activity: ModerationActivityContext | ActivityDTO | ActivityStatus,
    independent_sources: int,
    reports: int,
    *,
    source_kind: str | None = None,
    trusted: bool | None = None,
) -> ActivityStatus:
    """[pure] Decide target ``ActivityStatus`` from moderation policy, sources, and reports.

    Rules (Plan 4A — 05_Production_Roadmap_Plan.md §3):
    1. Escalation applies ONLY to ``PUBLISHED`` activities: reaching ``escalate_after_reports``
       hides the activity back to ``PENDING_REVIEW``; below threshold stays ``PUBLISHED``.
    2. ``PENDING_CONFIRMATION``, ``CANCELLED``, and ``REJECTED`` are returned unchanged.
    3. For new/pending submissions (``DRAFT`` / ``PENDING_REVIEW``):
       - ``open`` -> ``PUBLISHED``
       - ``admin_review`` -> ``PENDING_REVIEW``
       - ``hybrid`` -> ``PUBLISHED`` if trusted source OR
         (``auto_approve_min_independent_sources`` is not None and
         ``independent_sources >= auto_approve_min_independent_sources``), else ``PENDING_REVIEW``.
       - ``per_source_mode`` overrides ``policy.mode`` for matching ``source_kind``.
    """
    if isinstance(activity, ActivityStatus):
        current_status = activity
        resolved_kind = source_kind
        identifiers: tuple[str, ...] = ()
    elif isinstance(activity, ModerationActivityContext):
        current_status = activity.status
        resolved_kind = source_kind if source_kind is not None else activity.source_kind
        identifiers = activity.source_identifiers
    else:
        current_status = activity.status
        resolved_kind = source_kind
        urls = [u for u in (activity.canonical_url, *activity.source_urls) if u]
        identifiers = tuple(urls)
        if resolved_kind is None and urls:
            resolved_kind = detect_source_kind("url", urls[0])

    mode = effective_mode(policy, resolved_kind)
    if current_status == ActivityStatus.PUBLISHED:
        if mode != "open" and reports >= policy.escalate_after_reports:
            return ActivityStatus.PENDING_REVIEW
        return ActivityStatus.PUBLISHED

    if current_status in (
        ActivityStatus.PENDING_CONFIRMATION,
        ActivityStatus.CANCELLED,
        ActivityStatus.REJECTED,
    ):
        return current_status

    if mode == "open":
        return ActivityStatus.PUBLISHED
    if mode == "admin_review":
        return ActivityStatus.PENDING_REVIEW

    # hybrid mode
    if trusted is None:
        trusted_flag = is_trusted_source(policy, (), extra_identifiers=identifiers)
    else:
        trusted_flag = trusted
    if trusted_flag:
        return ActivityStatus.PUBLISHED
    threshold = policy.auto_approve_min_independent_sources
    if threshold is not None and independent_sources >= threshold:
        return ActivityStatus.PUBLISHED
    return ActivityStatus.PENDING_REVIEW
