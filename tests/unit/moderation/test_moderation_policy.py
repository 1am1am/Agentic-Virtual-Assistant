"""Pure unit tests for Plan 4A moderation policy and decide_status()."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from app.contracts.enums import ActivityStatus
from app.modules.moderation.policy import (
    ModerationActivityContext,
    ModerationPolicy,
    SourceContribution,
    count_independent_sources,
    decide_status,
    detect_source_kind,
    effective_mode,
    is_trusted_source,
    load_moderation_policy,
)

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)


def test_default_moderation_yaml_loads_with_plan4a_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MODERATION_MODE", raising=False)
    policy = load_moderation_policy()
    assert policy.mode == "admin_review"
    assert policy.auto_approve_min_independent_sources == 2
    assert policy.min_account_age_hours == 24
    assert policy.escalate_after_reports == 2
    assert policy.trusted_sources == ()
    assert policy.per_source_mode == {"facebook": "admin_review"}


def test_load_moderation_policy_validates_custom_and_invalid_yaml(tmp_path: Path) -> None:
    good = tmp_path / "good.yaml"
    good.write_text(
        "mode: hybrid\n"
        "auto_approve_min_independent_sources: null\n"
        "min_account_age_hours: 12\n"
        "escalate_after_reports: 3\n"
        "trusted_sources:\n"
        "  - ctsv@hcmus.edu.vn\n"
        "per_source_mode:\n"
        "  Facebook: admin_review\n",
        encoding="utf-8",
    )
    loaded = load_moderation_policy(good)
    assert loaded.mode == "hybrid"
    assert loaded.auto_approve_min_independent_sources is None
    assert loaded.min_account_age_hours == 12
    assert loaded.escalate_after_reports == 3
    assert loaded.trusted_sources == ("ctsv@hcmus.edu.vn",)
    assert loaded.per_source_mode == {"facebook": "admin_review"}

    bad = tmp_path / "bad.yaml"
    bad.write_text("mode: invalid_mode\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid moderation mode"):
        load_moderation_policy(bad)


def test_decide_status_open_mode_publishes_immediately() -> None:
    policy = ModerationPolicy(mode="open")
    ctx = ModerationActivityContext(status=ActivityStatus.PENDING_REVIEW, source_kind="text")
    assert decide_status(policy, ctx, independent_sources=0, reports=0) == ActivityStatus.PUBLISHED


def test_decide_status_admin_review_mode_holds_everything() -> None:
    policy = ModerationPolicy(mode="admin_review", trusted_sources=("ctsv@hcmus.edu.vn",))
    ctx = ModerationActivityContext(
        status=ActivityStatus.PENDING_REVIEW,
        source_kind="text",
        source_identifiers=("ctsv@hcmus.edu.vn",),
    )
    assert (
        decide_status(policy, ctx, independent_sources=10, reports=0)
        == ActivityStatus.PENDING_REVIEW
    )


def test_decide_status_hybrid_mode_independent_sources_threshold() -> None:
    policy = ModerationPolicy(mode="hybrid", auto_approve_min_independent_sources=2)
    ctx = ModerationActivityContext(status=ActivityStatus.PENDING_REVIEW, source_kind="text")
    assert (
        decide_status(policy, ctx, independent_sources=0, reports=0)
        == ActivityStatus.PENDING_REVIEW
    )
    assert (
        decide_status(policy, ctx, independent_sources=1, reports=0)
        == ActivityStatus.PENDING_REVIEW
    )
    assert decide_status(policy, ctx, independent_sources=2, reports=0) == ActivityStatus.PUBLISHED
    assert decide_status(policy, ctx, independent_sources=5, reports=0) == ActivityStatus.PUBLISHED


def test_decide_status_hybrid_mode_null_threshold_disables_auto_approve_except_trusted() -> None:
    policy = ModerationPolicy(
        mode="hybrid",
        auto_approve_min_independent_sources=None,
        trusted_sources=("page_doantruong", "ctsv@hcmus.edu.vn"),
    )
    untrusted = ModerationActivityContext(status=ActivityStatus.PENDING_REVIEW, source_kind="text")
    assert (
        decide_status(policy, untrusted, independent_sources=10, reports=0)
        == ActivityStatus.PENDING_REVIEW
    )
    trusted = ModerationActivityContext(
        status=ActivityStatus.PENDING_REVIEW,
        source_kind="text",
        source_identifiers=("CTSV@hcmus.edu.vn",),
    )
    assert (
        decide_status(policy, trusted, independent_sources=0, reports=0) == ActivityStatus.PUBLISHED
    )


def test_decide_status_per_source_mode_overrides_global_mode() -> None:
    policy = ModerationPolicy(
        mode="hybrid",
        auto_approve_min_independent_sources=2,
        trusted_sources=("page_doantruong",),
        per_source_mode={"facebook": "admin_review"},
    )
    fb_ctx = ModerationActivityContext(
        status=ActivityStatus.PENDING_REVIEW,
        source_kind="facebook",
        source_identifiers=("page_doantruong",),
    )
    assert effective_mode(policy, "facebook") == "admin_review"
    assert (
        decide_status(policy, fb_ctx, independent_sources=5, reports=0)
        == ActivityStatus.PENDING_REVIEW
    )
    text_ctx = ModerationActivityContext(status=ActivityStatus.PENDING_REVIEW, source_kind="text")
    assert (
        decide_status(policy, text_ctx, independent_sources=2, reports=0)
        == ActivityStatus.PUBLISHED
    )


def test_decide_status_escalate_after_reports_only_applies_to_published() -> None:
    published = ModerationActivityContext(status=ActivityStatus.PUBLISHED)
    for mode in ("admin_review", "hybrid"):
        policy = ModerationPolicy(mode=mode, escalate_after_reports=2)
        assert (
            decide_status(policy, published, independent_sources=1, reports=0)
            == ActivityStatus.PUBLISHED
        )
        assert (
            decide_status(policy, published, independent_sources=1, reports=1)
            == ActivityStatus.PUBLISHED
        )
        assert (
            decide_status(policy, published, independent_sources=1, reports=2)
            == ActivityStatus.PENDING_REVIEW
        )
        assert (
            decide_status(policy, published, independent_sources=1, reports=5)
            == ActivityStatus.PENDING_REVIEW
        )

    # Open mode preserves legacy MVP behavior (no admin moderation gate).
    open_policy = ModerationPolicy(mode="open", escalate_after_reports=2)
    assert (
        decide_status(open_policy, published, independent_sources=1, reports=5)
        == ActivityStatus.PUBLISHED
    )

    # Terminal / confirmation states stay untouched regardless of report count.
    review_policy = ModerationPolicy(mode="admin_review", escalate_after_reports=2)
    for state in (
        ActivityStatus.PENDING_CONFIRMATION,
        ActivityStatus.CANCELLED,
        ActivityStatus.REJECTED,
    ):
        assert decide_status(review_policy, state, independent_sources=0, reports=99) == state


def test_count_independent_sources_enforces_distinct_users_pages_and_account_age() -> None:
    u1, u2, u_new = uuid4(), uuid4(), uuid4()
    old_time = NOW - timedelta(hours=48)
    exact_time = NOW - timedelta(hours=24)
    too_new = NOW - timedelta(hours=23, minutes=59)

    # Same user submitting twice counts as 1.
    same_user = [
        SourceContribution(submitted_by=u1, submitter_created_at=old_time),
        SourceContribution(submitted_by=u1, submitter_created_at=old_time),
    ]
    assert count_independent_sources(same_user, min_account_age_hours=24, now=NOW) == 1

    # Two distinct aged users count as 2 (including exact 24h boundary).
    two_users = [
        SourceContribution(submitted_by=u1, submitter_created_at=old_time),
        SourceContribution(submitted_by=u2, submitter_created_at=exact_time),
    ]
    assert count_independent_sources(two_users, min_account_age_hours=24, now=NOW) == 2

    # Account younger than 24h does not count.
    with_new_account = [
        SourceContribution(submitted_by=u1, submitter_created_at=old_time),
        SourceContribution(submitted_by=u_new, submitter_created_at=too_new),
    ]
    assert count_independent_sources(with_new_account, min_account_age_hours=24, now=NOW) == 1

    # Distinct page_ids count separately; same page_id reposting counts once.
    pages = [
        SourceContribution(page_id="doantruong_hcmus"),
        SourceContribution(page_id="DOANTRUONG_HCMUS"),
        SourceContribution(page_id="fit_hcmus"),
    ]
    assert count_independent_sources(pages, min_account_age_hours=24, now=NOW) == 2


def test_is_trusted_source_and_detect_source_kind() -> None:
    policy = ModerationPolicy(trusted_sources=("ctsv@hcmus.edu.vn", "doantruong.hcmus.edu.vn"))
    assert is_trusted_source(policy, [SourceContribution(submitter_email="CTSV@hcmus.edu.vn")])
    assert is_trusted_source(
        policy, [SourceContribution(url="https://doantruong.hcmus.edu.vn/bai-viet-1")]
    )
    assert not is_trusted_source(
        policy, [SourceContribution(submitter_email="sv@student.hcmus.edu.vn")]
    )

    assert detect_source_kind("url", "https://www.facebook.com/doantruong/posts/123") == "facebook"
    assert detect_source_kind("url", "https://hcmus.edu.vn/tin-tuc/1") == "url"
    assert detect_source_kind("poster", None) == "poster"
    assert detect_source_kind("text", None) == "text"
