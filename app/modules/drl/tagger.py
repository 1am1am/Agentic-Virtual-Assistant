"""ĐRL feature tagger (Gemini, public fields only).

Owner: M5 | Layer: L4 | Status: implemented (T5.5)
Private to this module: other modules must not import it.
Module doc: docs/modules/M05_DRL_Evaluation_and_Scores.md
"""

from __future__ import annotations

import json
import logging

import app.modules.drl.regulation as regulation_mod
from app.contracts.activity import ActivityDTO
from app.contracts.drl import RegulationDTO, TaggerOutputLLM
from app.contracts.enums import LLMPurpose, OrganizerLevel
from app.core.errors import LLMOutputInvalidError, LLMUnavailableError
from app.llm.gateway import generate_structured, load_prompt
from app.llm.prompts import render_user
from app.modules.quality.guardrails import wrap_untrusted

logger = logging.getLogger(__name__)

PROMPT_VERSION = "drl_tagger/v2"

# Deterministic fallback when M4's regulation_mod.tag_feature_fallback is unavailable.
# Filtered against regulation.features so unknown features are never emitted.
_DEFAULT_TAG_FEATURE_FALLBACK: dict[str, tuple[str, ...]] = {
    "volunteer": ("volunteer_activity", "volunteer"),
    "community_service": ("volunteer_activity", "donation_and_charity"),
    "blood_donation": ("blood_donation_activity", "blood_donation", "volunteer_activity"),
    "environment": ("volunteer_activity",),
    "academic_seminar": ("academic_seminar_workshop", "academic_and_scientific_research"),
    "workshop_skills": ("academic_seminar_workshop", "academic_and_scientific_research"),
    "competition_academic": ("competition_participation",),
    "competition_sports": ("competition_participation",),
    "sports": ("political_cultural_sports_activity", "sports_festival_fitness"),
    "arts_culture": ("political_cultural_sports_activity",),
    "political_education": ("political_cultural_sports_activity", "legal_compliance_education"),
    "youth_union": ("student_class_union_leadership", "university_common_activities_support"),
    "club_activity": ("university_common_activities_support", "academic_seminar_workshop"),
    "survey_or_online_test": ("social_survey_activity",),
    "career": ("career_and_admission_consulting",),
}


def build_tagger_payload(activity: ActivityDTO, regulation: RegulationDTO) -> str:
    """Build the prompt payload using ONLY public activity fields (IO-10).

    Never includes ``created_by``, ``confirmed_by``, ``field_sources``, or any
    personal/user data. Announcement text is wrapped with ``wrap_untrusted()``.
    """
    public_text_parts = [f"Title: {activity.title}"]
    if activity.summary:
        public_text_parts.append(f"Summary: {activity.summary}")
    if activity.organizer:
        public_text_parts.append(f"Organizer: {activity.organizer}")
    if activity.explicit_drl:
        claims = [
            f"{c.category_text or ''}: {c.points_text} ({c.excerpt})" for c in activity.explicit_drl
        ]
        public_text_parts.append("Explicit ĐRL mentions: " + "; ".join(claims))

    wrapped_text = wrap_untrusted("\n".join(public_text_parts))
    metadata = {
        "allowed_features": list(regulation.features),
        "format": activity.format.value if activity.format is not None else None,
        "roles_offered": [r.value for r in activity.roles_offered],
        "tags": [t.value for t in activity.tags],
    }
    return f"Metadata:\n{json.dumps(metadata, ensure_ascii=False)}\n\nActivity:\n{wrapped_text}"


def filter_tagger_output(
    output: TaggerOutputLLM,
    regulation: RegulationDTO,
) -> TaggerOutputLLM:
    """Restrict LLM-returned features to ``regulation.features`` (preserving order, no duplicates)."""
    allowed = set(regulation.features)
    filtered: list[str] = []
    seen: set[str] = set()
    for feat in output.features:
        if feat in allowed and feat not in seen:
            filtered.append(feat)
            seen.add(feat)
    return TaggerOutputLLM(
        features=filtered,
        organizer_level=output.organizer_level,
        evidence=list(output.evidence),
    )


def fallback_tags(
    activity: ActivityDTO,
    regulation: RegulationDTO,
) -> tuple[list[str], OrganizerLevel]:
    """Deterministic fallback when the LLM tagger is unavailable."""
    allowed = set(regulation.features)
    fallback_fn = getattr(regulation_mod, "tag_feature_fallback", None)
    if callable(fallback_fn):
        raw = list(fallback_fn(regulation, activity.tags))
    else:
        raw = [
            feat
            for tag in activity.tags
            for feat in _DEFAULT_TAG_FEATURE_FALLBACK.get(tag.value, ())
        ]
    deduped = list(dict.fromkeys(f for f in raw if f in allowed))
    return deduped, OrganizerLevel.UNKNOWN


def tag_activity(
    activity: ActivityDTO,
    regulation: RegulationDTO,
) -> tuple[list[str], OrganizerLevel, bool]:
    """Tag public activity attributes via the LLM gateway, falling back on failure.

    Returns ``(features, organizer_level, used_fallback)``.
    """
    template = load_prompt(LLMPurpose.DRL_TAGGER, PROMPT_VERSION)
    payload = build_tagger_payload(activity, regulation)
    user_content = render_user(template, content=payload)

    try:
        result = generate_structured(
            purpose=LLMPurpose.DRL_TAGGER,
            prompt_version=template.version,
            system_instruction=template.system,
            user_content=user_content,
            schema=TaggerOutputLLM,
        )
    except (LLMUnavailableError, LLMOutputInvalidError):
        logger.warning(
            "drl_tagger failed for activity %s; using tag_feature_fallback",
            activity.id,
        )
        feats, org_level = fallback_tags(activity, regulation)
        return feats, org_level, True

    filtered = filter_tagger_output(result.value, regulation)
    return filtered.features, filtered.organizer_level, False
