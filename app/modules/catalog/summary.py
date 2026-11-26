"""Deterministic revision summaries (P0) and optional AI wording (P1).

Owner: M6 | Layer: L3 | Status: implementation
Private to this module: other modules must not import it.
Module doc: docs/modules/M06_Activity_Catalog_and_Dedup.md
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from app.contracts.activity import FieldChange
from app.contracts.enums import ActivityField, LLMPurpose
from app.llm.prompts import render_user
from app.modules.quality.guardrails import prepare_untrusted_text, wrap_untrusted

if TYPE_CHECKING:
    from pydantic import JsonValue

    from app.llm.schema import PromptTemplate


CHANGE_SUMMARY_PROMPT_VERSION = "change_summary/v1"
_PUBLIC_FIELDS = frozenset(
    {
        ActivityField.TITLE,
        ActivityField.FORMAT,
        ActivityField.LOCATION,
        ActivityField.START,
        ActivityField.END,
        ActivityField.SESSIONS,
        ActivityField.ATTENDANCE,
        ActivityField.REGISTRATION_DEADLINE,
        ActivityField.TAGS,
        ActivityField.STATUS,
    }
)
_MAX_PROMPT_CHARS = 4_000
_MAX_SUMMARY_CHARS = 240
_PRIVATE_PATTERN = re.compile(
    r"[\w.+-]+@[\w.-]+\.\w+|https?://|\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
_NEGATION_OR_UNCHANGED = re.compile(r"\b(?:không|chưa|chẳng|chả|vẫn)\b", re.IGNORECASE)
_NUMBER = re.compile(r"\d+")
_WORD = re.compile(r"\w+(?:[./:-]\w+)*")
_SENTENCE_BREAK = re.compile(r"[.!?](?:[\"”’)]*)\s")
_MARKUP = re.compile(r"[<>`*#_~|\[\]]|^(?:[-+]|\d+[.)])\s|^tóm tắt\s*:", re.IGNORECASE)


class SummaryError(ValueError):
    """Base exception for revision summary formatting errors."""


class MissingFieldLabelError(SummaryError, KeyError):
    """Raised when an ActivityField label is missing from field_labels."""


class BlankFieldLabelError(SummaryError):
    """Raised when an ActivityField label is blank or whitespace only."""


def format_revision_value(value: JsonValue) -> str:
    """Format a recorded revision value for deterministic plain-text summary.

    [pure]
    Converts a JsonValue into a human-readable plain text representation:
    - None -> "Chưa có"
    - True -> "Có"
    - False -> "Không"
    - "" -> '""' (empty string JSON quoted to distinguish from null)
    - str -> unchanged (exact string, no normalization)
    - int -> exact JSON string representation
    - float -> exact JSON representation (finite floats only)
    - list/dict -> json.dumps(ensure_ascii=False, allow_nan=False) preserving
      source list/key order without Unicode or whitespace normalization.

    Parameters:
        value: The JsonValue to format.

    Returns:
        Formatted plain-text string representation.

    Raises:
        ValueError: If a float (or nested float in list/dict) is non-finite (NaN, Inf, -Inf).
        TypeError: If value is not a supported JSON-compatible type.

    Examples:
        >>> format_revision_value(None)
        'Chưa có'
        >>> format_revision_value(True)
        'Có'
        >>> format_revision_value(False)
        'Không'
        >>> format_revision_value("")
        '""'
        >>> format_revision_value("Hội thảo Khoa học")
        'Hội thảo Khoa học'
        >>> format_revision_value(42)
        '42'
        >>> format_revision_value(3.14)
        '3.14'
        >>> format_revision_value(["session1", "session2"])
        '["session1", "session2"]'
        >>> format_revision_value({"b": 2, "a": 1})
        '{"b": 2, "a": 1}'
    """
    if value is None:
        return "Chưa có"

    if isinstance(value, bool):
        return "Có" if value else "Không"

    if isinstance(value, str):
        return '""' if value == "" else str(value)

    if isinstance(value, int):
        return str(value)

    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Non-finite float value is not permitted: {value}")
        return json.dumps(value, ensure_ascii=False, allow_nan=False)

    if isinstance(value, (list, dict)):
        try:
            return json.dumps(value, ensure_ascii=False, allow_nan=False)
        except ValueError as exc:
            raise ValueError(
                f"Non-finite float value in composite structure is not permitted: {exc}"
            ) from exc
        except TypeError as exc:
            raise TypeError(f"Non-JSON-serializable value in composite structure: {exc}") from exc

    raise TypeError(f"Unsupported value type for revision summary: {type(value).__name__}")


def template_change_summary(
    changes: Sequence[FieldChange],
    *,
    field_labels: Mapping[ActivityField, str],
) -> str | None:
    """Produce deterministic P0 plain text change summary from recorded field changes.

    [pure]
    For each change in `changes` in source order, generates:
        "Cập nhật: {field_vi} đổi từ {old} sang {new}."
    and joins them with a single space.

    Returns None if `changes` is empty.

    Parameters:
        changes: Sequence of recorded FieldChange DTOs.
        field_labels: Mapping from ActivityField to its Vietnamese label.
            Labels are injected by the caller from authoritative vocabulary;
            no labels are read from disk or hardcoded here.

    Returns:
        Joined sentence string, or None if changes is empty.

    Raises:
        TypeError: If changes is not a sequence, contains non-FieldChange elements,
            or if field_labels is not a Mapping.
        MissingFieldLabelError: If any field present in changes has no entry in field_labels.
        BlankFieldLabelError: If any field present in changes has a blank/whitespace label.
        ValueError: If any revision value contains a non-finite float.

    Examples:
        >>> from app.contracts.activity import FieldChange
        >>> from app.contracts.enums import ActivityField
        >>> labels = {ActivityField.TITLE: "Tên hoạt động", ActivityField.LOCATION: "Địa điểm"}
        >>> c1 = FieldChange(field=ActivityField.TITLE, old="A", new="B")
        >>> template_change_summary([c1], field_labels=labels)
        'Cập nhật: Tên hoạt động đổi từ A sang B.'
        >>> template_change_summary([], field_labels=labels) is None
        True
    """
    if changes is None or isinstance(changes, (str, bytes)) or not isinstance(changes, Sequence):
        raise TypeError(f"changes must be a Sequence[FieldChange], got {type(changes).__name__}")

    if field_labels is None or not isinstance(field_labels, Mapping):
        raise TypeError(
            f"field_labels must be a Mapping[ActivityField, str], got {type(field_labels).__name__}"
        )

    # Validate all elements are FieldChange instances before any processing
    # so no trailing invalid element is hidden by early exit.
    for idx, change in enumerate(changes):
        if not isinstance(change, FieldChange):
            raise TypeError(f"changes[{idx}] must be a FieldChange, got {type(change).__name__}")

    if not changes:
        return None

    sentences: list[str] = []
    for change in changes:
        field = change.field
        if field in field_labels:
            label = field_labels[field]
        elif hasattr(field, "value") and field.value in field_labels:
            label = field_labels[field.value]
        else:
            field_name = field.value if hasattr(field, "value") else str(field)
            raise MissingFieldLabelError(
                f"Missing required label for activity field: '{field_name}'"
            )

        if not isinstance(label, str):
            raise TypeError(f"Label for field '{field}' must be a str, got {type(label).__name__}")

        clean_label = label.strip()
        if not clean_label:
            field_name = field.value if hasattr(field, "value") else str(field)
            raise BlankFieldLabelError(f"Label for activity field '{field_name}' cannot be blank")

        old_str = format_revision_value(change.old)
        new_str = format_revision_value(change.new)

        sentences.append(f"Cập nhật: {clean_label} đổi từ {old_str} sang {new_str}.")

    return " ".join(sentences)


_format_revision_value = format_revision_value


def generate_change_summary(
    changes: Sequence[FieldChange],
    *,
    field_labels: Mapping[ActivityField, str],
    enabled: bool = False,
    generate_text: Callable[..., Any] | None = None,
    system_instruction: str | None = None,
    prompt: PromptTemplate | None = None,
    llm_errors: tuple[type[Exception], ...] = (),
) -> str | None:
    """Produce concise Vietnamese change summary with optional P1 LLM and P0 fallback.

    Parameters:
        changes: Sequence of display-formatted FieldChange objects (old/new must be str).
        field_labels: Mapping from ActivityField to its Vietnamese label.
        enabled: Feature flag; if False, falls back to deterministic P0 template.
        generate_text: Real M1 gateway text generator callback.
        system_instruction: Resolved system instruction prompt.
        prompt: Loaded prompt; supplies the system instruction, user template and version.
        llm_errors: Injected tuple of documented M1 LLM error classes to catch for P0 fallback.

    Returns:
        One concise sentence summarizing changes, or None if changes is empty.
    """
    if not isinstance(enabled, bool):
        raise TypeError(f"enabled must be a bool, got {type(enabled).__name__}")

    if changes is None or isinstance(changes, (str, bytes)) or not isinstance(changes, Sequence):
        raise TypeError(f"changes must be a Sequence[FieldChange], got {type(changes).__name__}")

    if field_labels is None or not isinstance(field_labels, Mapping):
        raise TypeError(
            f"field_labels must be a Mapping[ActivityField, str], got {type(field_labels).__name__}"
        )

    for idx, change in enumerate(changes):
        if not isinstance(change, FieldChange):
            raise TypeError(f"changes[{idx}] must be a FieldChange, got {type(change).__name__}")
        if not isinstance(change.old, str) or not isinstance(change.new, str):
            raise TypeError(
                f"Display change values must be plain strings, got old={type(change.old).__name__}, new={type(change.new).__name__}"
            )

    # Compute once before handing control to an injected gateway. Fallback must
    # not depend on containers a callback/concurrent caller might have mutated.
    fallback = template_change_summary(changes, field_labels=field_labels)
    if not changes or not enabled or any(change.field not in _PUBLIC_FIELDS for change in changes):
        return fallback

    if not callable(generate_text):
        raise TypeError("generate_text must be callable when enabled is True")

    if prompt is not None:
        system_instruction = prompt.system
    if not isinstance(system_instruction, str) or not system_instruction.strip():
        raise ValueError("system_instruction must be a non-empty string when enabled is True")

    if not isinstance(llm_errors, tuple):
        raise TypeError(
            f"llm_errors must be a tuple of Exception classes, got {type(llm_errors).__name__}"
        )

    for err_cls in llm_errors:
        if (
            not isinstance(err_cls, type)
            or not issubclass(err_cls, Exception)
            or err_cls is Exception
            or err_cls is BaseException
            or err_cls.__module__ == "builtins"
        ):
            raise TypeError(
                f"llm_errors items must be specific Exception subclasses (excluding Exception and BaseException), got {err_cls!r}"
            )

    items: list[dict[str, str]] = []
    for change in changes:
        if max(len(change.old), len(change.new)) > _MAX_PROMPT_CHARS:
            return fallback
        old = prepare_untrusted_text(change.old, max_chars=_MAX_PROMPT_CHARS)
        new = prepare_untrusted_text(change.new, max_chars=_MAX_PROMPT_CHARS)
        if not old or not new or old == new or _PRIVATE_PATTERN.search(old + "\n" + new):
            return fallback
        items.append({"field": field_labels[change.field].strip(), "old_vi": old, "new_vi": new})

    # Preserve literal angle brackets in JSON values without emitting a nested delimiter.
    payload = json.dumps(items, ensure_ascii=False).replace("<", "\\u003c")
    if len(payload) > _MAX_PROMPT_CHARS:
        return fallback
    rendered = render_user(prompt, changes_json=payload) if prompt is not None else payload
    user_content = wrap_untrusted(rendered)

    try:
        response = generate_text(
            purpose=LLMPurpose.CHANGE_SUMMARY,
            prompt_version=prompt.version if prompt is not None else CHANGE_SUMMARY_PROMPT_VERSION,
            system_instruction=system_instruction,
            user_content=user_content,
            temperature=0.3,
            cacheable=True,
        )
    except llm_errors:
        return fallback

    value = getattr(response, "value", None)
    if not isinstance(value, str) or not _valid_generated_summary(value.strip(), items):
        return fallback
    return str(value).strip()


def _valid_generated_summary(text: str, items: Sequence[Mapping[str, str]]) -> bool:
    """Check format and look for evidence of each change in the generated sentence."""
    if not (
        0 < len(text) <= _MAX_SUMMARY_CHARS
        and text[-1] in ".!?"
        and len(text.splitlines()) == 1
        and "\t" not in text
        and prepare_untrusted_text(text) == text
        and not _SENTENCE_BREAK.search(text)
        and not _NEGATION_OR_UNCHANGED.search(text)
        and not _MARKUP.search(text)
        and not _PRIVATE_PATTERN.search(text)
    ):
        return False
    words = set(_WORD.findall(text.casefold()))
    allowed_numbers: set[str] = set()
    for item in items:
        old, new = item["old_vi"], item["new_vi"]
        allowed_numbers.update(_NUMBER.findall(old + " " + new))
        new_words = set(_WORD.findall(new.casefold()))
        changed_words = new_words - set(_WORD.findall(old.casefold()))
        if not words & (changed_words or new_words):
            return False
    return set(_NUMBER.findall(text)) <= allowed_numbers


_generate_change_summary = generate_change_summary

__all__ = [
    "BlankFieldLabelError",
    "MissingFieldLabelError",
    "SummaryError",
    "format_revision_value",
    "template_change_summary",
]
