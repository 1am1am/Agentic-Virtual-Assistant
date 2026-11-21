"""ĐRL feature tagger (Gemini, public fields only).

Owner: M5 | Layer: L4 | Status: partial (T5.5 prep functions ready; gateway call waiting for T1.6)
Private to this module: other modules must not import it.
Module doc: docs/modules/M05_DRL_Evaluation_and_Scores.md
"""

from __future__ import annotations

import json

import app.modules.drl.regulation as regulation_mod
from app.contracts.activity import ActivityDTO
from app.contracts.drl import RegulationDTO, TaggerOutputLLM
from app.contracts.enums import OrganizerLevel
from app.modules.quality.guardrails import wrap_untrusted

PROMPT_VERSION = "drl_tagger/v1"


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
    fallback_fn = getattr(regulation_mod, "tag_feature_fallback", None)
    if callable(fallback_fn):
        raw = list(fallback_fn(regulation, activity.tags))
        allowed = set(regulation.features)
        return [f for f in raw if f in allowed], OrganizerLevel.UNKNOWN
    return [], OrganizerLevel.UNKNOWN
