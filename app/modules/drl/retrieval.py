"""P1 (DRL-04): regulation passage chunking, indexing and retrieval for "Vì sao?".

Owner: M4 | Layer: L1 | Status: implemented (T4.9)
Contract: docs/03 §4.6, docs/handoff/Module_IO_Rules.md §10.4
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.contracts.drl import RegulationDTO, RulePassage
from app.core.errors import LLMUnavailableError
from app.llm import gateway
from app.llm.embeddings import MAX_EMBED_BATCH, batched, l2_normalize
from app.models.regulation import PASSAGE_MAX_CHARACTERS, RegulationPassage
from app.modules.drl.regulation_loader import get_active_regulation, get_regulation

_TOKEN_RE = re.compile(r"\w+")
_DISABLED_FLAGS = frozenset({"0", "false", "no", "off"})


def _passages_feature_enabled() -> bool:
    raw = os.environ.get("FEATURE_REGULATION_PASSAGES")
    if raw is None:
        return True
    return raw.strip().lower() not in _DISABLED_FLAGS


def _chunk_text(text: str, *, max_chars: int = PASSAGE_MAX_CHARACTERS) -> list[str]:
    """Split ``text`` into non-empty chunks of at most ``max_chars`` characters."""
    cleaned = " ".join(text.split())
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]
    chunks: list[str] = []
    start = 0
    while start < len(cleaned):
        end = min(start + max_chars, len(cleaned))
        if end < len(cleaned):
            split_at = cleaned.rfind(" ", start, end)
            if split_at > start:
                end = split_at
        part = cleaned[start:end].strip()
        if part:
            chunks.append(part)
        start = end
    return chunks


def build_passages_for_regulation(
    regulation: RegulationDTO,
) -> list[tuple[UUID | None, str, str]]:
    """Build ``(rule_id, heading, text)`` passages from a regulation's rules."""
    category_names = {cat.code: cat.name for cat in regulation.categories}
    passages: list[tuple[UUID | None, str, str]] = []
    for rule in regulation.rules:
        heading = f"{rule.code} · {rule.citation}"
        category_label = category_names.get(rule.category_code, rule.category_code)
        body = (
            f"{rule.description}. {rule.source_text} "
            f"(Nhóm {rule.category_code}: {category_label}; căn cứ: {rule.citation})"
        )
        for chunk in _chunk_text(body, max_chars=PASSAGE_MAX_CHARACTERS):
            passages.append((rule.id, heading, chunk))
    return passages


def index_regulation_passages(db: Session, regulation_version_id: UUID) -> int:
    """Chunk and store ``regulation_passages`` with optional Gemini embeddings.

    Replaces any existing passages for ``regulation_version_id`` so repeated calls are
    idempotent. Sends only public regulation text to ``app.llm.gateway.embed_texts``.
    Does not commit the session.
    """
    regulation = get_regulation(db, regulation_version_id)
    passages = build_passages_for_regulation(regulation)

    db.execute(
        delete(RegulationPassage).where(
            RegulationPassage.regulation_version_id == regulation_version_id
        )
    )
    if not passages:
        db.flush()
        return 0

    vectors: list[list[float] | None] = []
    if get_settings().text_embeddings_provider == "gemini":
        texts = [text for _, _, text in passages]
        for batch in batched(texts, MAX_EMBED_BATCH):
            vectors.extend(gateway.embed_texts(list(batch), task="retrieval_document"))
    else:
        vectors = [None] * len(passages)

    for (rule_id, heading, text), vector in zip(passages, vectors, strict=True):
        db.add(
            RegulationPassage(
                regulation_version_id=regulation_version_id,
                rule_id=rule_id,
                heading=heading,
                text=text,
                embedding=l2_normalize(vector) if vector is not None else None,
            )
        )
    db.flush()
    return len(passages)


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    norm_a = l2_normalize(a)
    norm_b = l2_normalize(b)
    return float(sum(x * y for x, y in zip(norm_a, norm_b, strict=True)))


def _lexical_overlap(query: str, text: str) -> float:
    q_tokens = set(_TOKEN_RE.findall(query.lower()))
    if not q_tokens:
        return 0.0
    t_tokens = set(_TOKEN_RE.findall(text.lower()))
    if not t_tokens:
        return 0.0
    return len(q_tokens & t_tokens) / len(q_tokens)


def retrieve_rule_passages(db: Session, query: str, k: int = 3) -> list[RulePassage]:
    """Return up to ``k`` passages of the active regulation most relevant to ``query``.

    Uses embeddings via ``app.llm.gateway.embed_texts`` (public text only). Falls back
    to deterministic token overlap when the LLM gateway is unavailable or embeddings
    have not yet been generated for stored passages.
    """
    if not _passages_feature_enabled() or k <= 0 or not query.strip():
        return []

    regulation = get_active_regulation(db)
    if regulation is None:
        return []

    rows = db.scalars(
        select(RegulationPassage).where(RegulationPassage.regulation_version_id == regulation.id)
    ).all()
    if not rows:
        return []

    rule_codes = {rule.id: rule.code for rule in regulation.rules}

    query_vector: list[float] | None = None
    if get_settings().text_embeddings_provider == "gemini" and any(
        row.embedding is not None for row in rows
    ):
        try:
            vectors = gateway.embed_texts([query.strip()], task="retrieval_query")
            query_vector = vectors[0] if vectors else None
        except LLMUnavailableError:
            query_vector = None

    scored: list[tuple[float, str, RulePassage]] = []
    for row in rows:
        if query_vector is not None and row.embedding is not None:
            score = _cosine_similarity(query_vector, row.embedding)
        else:
            score = _lexical_overlap(query, f"{row.heading} {row.text}")
        passage = RulePassage(
            id=row.id,
            heading=row.heading,
            text=row.text,
            rule_code=rule_codes.get(row.rule_id) if row.rule_id is not None else None,
            score=round(score, 6),
        )
        scored.append((score, row.heading, passage))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in scored[:k]]
