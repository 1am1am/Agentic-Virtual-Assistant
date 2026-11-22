"""to_gemini_schema(), LLMResult, PromptTemplate, Part.

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk A; contracts 1.3.1: every property is required)
Shared platform code (owner M1). Any module may import it.
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

from typing import Any

from pydantic import BaseModel

from app.contracts.common import FrozenModel
from app.contracts.enums import LLMPurpose

# JSON-Schema keywords that survive the conversion (the subset Gemini's `Schema` understands).
# TODO(T1.6 smoke test, DEV-07): confirm against the installed google-genai.
_KEPT_KEYWORDS = frozenset(
    {
        "type",
        "format",
        "description",
        "enum",
        "items",
        "properties",
        "required",
        "minItems",
        "maxItems",
        "minimum",
        "maximum",
    }
)
# Keywords that Pydantic emits but Gemini rejects or ignores: dropped silently
# (M01 §8: `additionalProperties` comes from extra="forbid", `title` from every model/field).
_DROPPED_KEYWORDS = frozenset({"title", "additionalProperties", "default", "examples", "$defs"})
_NULL_TYPE: dict[str, Any] = {"type": "null"}


class Part(FrozenModel):
    """Binary input for a multimodal call (P1 poster only). P0 prompts are plain `str`."""

    mime_type: str
    data: bytes


class LLMResult[T](FrozenModel):
    """A validated gateway result (docs/03 §6)."""

    value: T
    model_id: str
    prompt_version: str
    cache_hit: bool
    latency_ms: int


class PromptTemplate(FrozenModel):
    """A parsed `prompts/<purpose>/vN.md` file (docs/03 §6).

    `user_template` keeps its `{placeholder}` tokens; fill them with
    `app.llm.prompts.render_user`.
    """

    purpose: LLMPurpose
    version: str  # "<purpose>/vN"
    system: str
    user_template: str
    model_notes: str | None = None


def to_gemini_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Convert a Pydantic model into the JSON-Schema subset Gemini accepts.

    Inlines every `$ref` / `$defs`, turns `anyOf: [X, {"type": "null"}]` into `X` plus
    `nullable: true`, turns a single-value `const` into a one-value `enum`, and drops
    `title`, `additionalProperties` and `default`, and lists EVERY property of an object as
    required (Pydantic omits defaulted fields, but Gemini must return them: a field with a Python
    default, such as `LLMActivity.notice`, only keeps old outputs valid). Recursive models, unions of two or more
    non-null types and any other keyword raise `ValueError`, so an unsupported schema fails in
    a unit test instead of at the API.

    >>> from pydantic import BaseModel
    >>> class Box(BaseModel):
    ...     size: int | None
    >>> to_gemini_schema(Box)["properties"]["size"]
    {'type': 'integer', 'nullable': True}
    """
    if not (isinstance(model, type) and issubclass(model, BaseModel)):
        raise TypeError(f"to_gemini_schema expects a Pydantic model class, got {model!r}")
    raw = model.model_json_schema()
    defs: dict[str, Any] = raw.get("$defs", {})
    return _convert(raw, defs, ())


def _convert(node: Any, defs: dict[str, Any], resolving: tuple[str, ...]) -> dict[str, Any]:
    """Convert one schema node (recursive helper of `to_gemini_schema`)."""
    if not isinstance(node, dict):
        raise ValueError(f"schema node must be an object, got {node!r}")

    base: dict[str, Any] = {}
    nullable = False
    rest = dict(node)

    # 1. $ref (and the single-item allOf older Pydantic versions emit around it).
    ref = rest.pop("$ref", None)
    all_of = rest.pop("allOf", None)
    if all_of is not None:
        if len(all_of) != 1:
            raise ValueError("allOf with more than one item is not supported")
        base = _resolve_variant(all_of[0], defs, resolving)
    if ref is not None:
        base = _resolve_variant({"$ref": ref}, defs, resolving)

    # 2. anyOf: only `X | None` is supported.
    any_of = rest.pop("anyOf", None)
    if any_of is not None:
        non_null = [v for v in any_of if v != _NULL_TYPE]
        if len(non_null) != 1:
            raise ValueError(
                "only `X | None` unions are supported (anyOf needs exactly one non-null branch)"
            )
        base = _resolve_variant(non_null[0], defs, resolving)
        nullable = len(non_null) != len(any_of)

    # 3. const -> one-value enum.
    if "const" in rest:
        value = rest.pop("const")
        base = {**base, "enum": [value]}
        if "type" not in base and isinstance(value, str):
            base["type"] = "string"

    # 4. Remaining keywords on this node (siblings override what came from the $ref/anyOf).
    out = dict(base)
    for key, value in rest.items():
        if key in _DROPPED_KEYWORDS:
            continue
        if key not in _KEPT_KEYWORDS:
            raise ValueError(f"unsupported JSON-Schema keyword for Gemini: {key!r}")
        if key == "properties":
            out[key] = {name: _convert(sub, defs, resolving) for name, sub in value.items()}
        elif key == "items":
            out[key] = _convert(value, defs, resolving)
        else:
            out[key] = value
    if isinstance(out.get("properties"), dict):
        out["required"] = list(out["properties"])
    if out.get("type") == "null":
        raise ValueError("a bare `null` type is not supported")
    if nullable:
        out["nullable"] = True
    return out


def _resolve_variant(
    variant: dict[str, Any], defs: dict[str, Any], resolving: tuple[str, ...]
) -> dict[str, Any]:
    """Convert one branch of an anyOf/allOf/$ref, following `$ref` into `$defs`."""
    ref = variant.get("$ref")
    if ref is None:
        return _convert(variant, defs, resolving)
    name = ref.rsplit("/", 1)[-1]
    if name in resolving:
        raise ValueError(f"recursive schema is not supported (cycle through {name!r})")
    if name not in defs:
        raise ValueError(f"unresolvable $ref: {ref!r}")
    return _convert(defs[name], defs, (*resolving, name))
