"""Loads campuses, faculties and activity tag vocabularies; text folding and alias matching.

Owner: M2 | Layer: L2
Private to this module: other modules must not import it.
Module doc: docs/modules/M02_AI_Extraction.md §7 step 4.6; data files in data/vocab/ (T2.1).

Files are read once (`default_vocab`); the matching functions are pure and take a `Vocab`.
"""

import re
import unicodedata
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import yaml
from rapidfuzz import fuzz

VOCAB_DIR = Path(__file__).resolve().parents[3] / "data" / "vocab"
FUZZY_THRESHOLD = 85  # M02 §7 step 4.6
FUZZY_MIN_ALIAS_LENGTH = 6  # shorter aliases ("cs1", "fit") must match as whole words


@dataclass(frozen=True)
class CodeEntry:
    """One campus or faculty: code, display name and folded match terms (name + aliases)."""

    code: str
    name: str
    terms: tuple[str, ...]


@dataclass(frozen=True)
class Vocab:
    campuses: tuple[CodeEntry, ...]
    faculties: tuple[CodeEntry, ...]
    tags: frozenset[str]


def fold(text: str) -> str:
    """Lowercase, remove Vietnamese diacritics, unify dashes and spaces.

    >>> fold("  Cơ sở  Nguyễn Văn Cừ – Q.5 ")
    'co so nguyen van cu - q.5'
    >>> fold("Đông Hoà") == fold("đông hòa")
    True
    """
    text = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    text = re.sub(r"[‐-―−]", "-", text.lower())
    return re.sub(r"\s+", " ", text).strip()


def _entries(path: Path) -> tuple[CodeEntry, ...]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return tuple(
        CodeEntry(
            code=code,
            name=entry["name"],
            terms=tuple(dict.fromkeys(fold(t) for t in [entry["name"], *entry["aliases"]])),
        )
        for code, entry in data.items()
    )


def load_vocab(directory: Path = VOCAB_DIR) -> Vocab:
    """Read the three vocabulary files of `directory`."""
    tags = yaml.safe_load((directory / "activity_tags.yaml").read_text(encoding="utf-8")) or {}
    return Vocab(
        campuses=_entries(directory / "campuses.yaml"),
        faculties=_entries(directory / "faculties.yaml"),
        tags=frozenset(tags),
    )


@cache
def default_vocab() -> Vocab:
    """The repository vocabulary, loaded once per process."""
    return load_vocab()


def match_code(text: str | None, entries: tuple[CodeEntry, ...]) -> str | None:
    """Code whose name or alias appears in `text`, or None if none or ambiguous.

    Whole-word match first (after folding); otherwise fuzzy partial match >= 85 for terms of at
    least 6 characters. Several codes -> the one with the strictly longest matching term, else None.

    >>> e = (CodeEntry("nvc", "Cơ sở Nguyễn Văn Cừ", ("nguyen van cu", "cs1")),
    ...      CodeEntry("linh_trung", "Cơ sở Linh Trung", ("linh trung", "cs2")))
    >>> match_code("Hội trường I, 227 Nguyễn Văn Cừ, Q5", e)
    'nvc'
    >>> match_code("CS2 - Linh Trung", e)
    'linh_trung'
    >>> match_code("CS1 và CS2", e) is None
    True
    >>> match_code("Nhà văn hoá Thanh niên", e) is None
    True
    """
    if not text or not text.strip():
        return None
    folded = fold(text)
    best: dict[str, int] = {}
    for entry in entries:
        for term in entry.terms:
            if re.search(rf"(?<!\w){re.escape(term)}(?!\w)", folded):
                best[entry.code] = max(best.get(entry.code, 0), len(term))
    if not best:
        for entry in entries:
            for term in entry.terms:
                if (
                    len(term) >= FUZZY_MIN_ALIAS_LENGTH
                    and fuzz.partial_ratio(term, folded) >= FUZZY_THRESHOLD
                ):
                    best[entry.code] = max(best.get(entry.code, 0), len(term))
    if not best:
        return None
    ranked = sorted(best.items(), key=lambda item: item[1], reverse=True)
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None
    return ranked[0][0]
