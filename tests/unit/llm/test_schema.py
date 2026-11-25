"""Unit tests for app/llm/schema.py: to_gemini_schema and the shared LLM types.

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk A)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import json
from typing import Any, Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.contracts.drl import TaggerOutputLLM
from app.contracts.enums import ActivityFormat, LLMPurpose
from app.contracts.extraction import ExtractionOutputLLM
from app.llm.schema import LLMResult, Part, PromptTemplate, to_gemini_schema

FORBIDDEN_KEYS = {
    "$ref",
    "$defs",
    "anyOf",
    "allOf",
    "additionalProperties",
    "title",
    "default",
    "const",
}


def walk(node: Any):
    """Yield every schema node: the root, each property schema and each `items` schema.

    A `properties` mapping is not a schema node itself (a field may be called "title").
    """
    yield node
    for sub in node.get("properties", {}).values():
        yield from walk(sub)
    if "items" in node:
        yield from walk(node["items"])


def find_property(schema: dict[str, Any], name: str) -> dict[str, Any]:
    """Return the first property called `name` anywhere in the schema."""
    for node in walk(schema):
        props = node.get("properties")
        if isinstance(props, dict) and name in props:
            return props[name]
    raise AssertionError(f"property {name!r} not found")


class _Color(BaseModel):
    name: str


class _Plain(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(description="A text.")
    count: int | None
    ratio: float
    flag: bool
    mode: Literal["and", "or"] | None
    only: Literal["fixed"]
    tags: list[ActivityFormat]
    color: _Color | None
    colors: list[_Color]


class _Node(BaseModel):
    child: "_Node | None" = None


class _Union(BaseModel):
    value: int | str


class _Pattern(BaseModel):
    code: str = Field(pattern=r"^[A-Z]+$")


@pytest.mark.parametrize("model", [ExtractionOutputLLM, TaggerOutputLLM])
def test_real_llm_schemas_convert_cleanly(model: type[BaseModel]) -> None:
    schema = to_gemini_schema(model)
    assert schema["type"] == "object"
    for node in walk(schema):
        assert not (FORBIDDEN_KEYS & node.keys()), node
    json.dumps(schema)  # serializable as-is


@pytest.mark.parametrize("model", [ExtractionOutputLLM, TaggerOutputLLM])
def test_every_object_keeps_all_fields_required(model: type[BaseModel]) -> None:
    for node in walk(to_gemini_schema(model)):
        if node.get("type") == "object" and "properties" in node:
            assert sorted(node["required"]) == sorted(node["properties"])


class _WithDefault(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    flag: bool = False


def test_a_field_with_a_python_default_is_still_required_for_gemini() -> None:
    """Pydantic leaves defaulted fields out of `required`; Gemini must still return them."""
    schema = to_gemini_schema(_WithDefault)
    assert sorted(schema["required"]) == ["flag", "name"]
    assert "default" not in schema["properties"]["flag"]


def test_extraction_nullable_enum_is_inlined() -> None:
    fmt = find_property(to_gemini_schema(ExtractionOutputLLM), "format")
    assert fmt["nullable"] is True
    assert fmt["type"] == "string"
    assert set(fmt["enum"]) == {m.value for m in ActivityFormat}


def test_extraction_list_of_enums_is_inlined() -> None:
    roles = find_property(to_gemini_schema(ExtractionOutputLLM), "roles_offered")
    assert roles["type"] == "array"
    assert roles["items"]["type"] == "string"
    assert "participant" in roles["items"]["enum"]


def test_extraction_activities_items_are_objects() -> None:
    activities = find_property(to_gemini_schema(ExtractionOutputLLM), "activities")
    assert activities["type"] == "array"
    assert activities["items"]["type"] == "object"
    assert "title" in activities["items"]["properties"]


def test_tagger_has_no_points_field() -> None:
    names = {
        name
        for node in walk(to_gemini_schema(TaggerOutputLLM))
        for name in node.get("properties", {})
    }
    assert not {n for n in names if "point" in n.lower()}


def test_plain_model_conversion() -> None:
    props = to_gemini_schema(_Plain)["properties"]
    assert props["text"] == {"type": "string", "description": "A text."}
    assert props["count"] == {"type": "integer", "nullable": True}
    assert props["ratio"] == {"type": "number"}
    assert props["flag"] == {"type": "boolean"}
    assert props["mode"] == {"type": "string", "enum": ["and", "or"], "nullable": True}
    assert props["only"] == {"type": "string", "enum": ["fixed"]}
    assert props["tags"]["items"]["enum"] == [m.value for m in ActivityFormat]
    assert props["color"]["nullable"] is True
    assert props["color"]["properties"] == {"name": {"type": "string"}}
    assert props["colors"]["items"]["type"] == "object"


def test_conversion_is_deterministic_and_does_not_change_the_model() -> None:
    before = _Plain.model_json_schema()
    first = to_gemini_schema(_Plain)
    second = to_gemini_schema(_Plain)
    assert first == second
    assert _Plain.model_json_schema() == before


def test_recursive_model_is_rejected() -> None:
    with pytest.raises(ValueError, match="recursive"):
        to_gemini_schema(_Node)


def test_union_of_two_types_is_rejected() -> None:
    with pytest.raises(ValueError, match="X \\| None"):
        to_gemini_schema(_Union)


def test_unsupported_keyword_is_rejected() -> None:
    with pytest.raises(ValueError, match="pattern"):
        to_gemini_schema(_Pattern)


def test_non_model_is_rejected() -> None:
    with pytest.raises(TypeError):
        to_gemini_schema(dict)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        to_gemini_schema(_Plain.model_construct())  # type: ignore[arg-type]


def test_llm_result_is_frozen_and_generic() -> None:
    result = LLMResult[_Color](
        value=_Color(name="red"),
        model_id="m",
        prompt_version="extraction/v1",
        cache_hit=False,
        latency_ms=12,
    )
    assert result.value.name == "red"
    with pytest.raises(ValidationError):
        result.cache_hit = True  # type: ignore[misc]
    with pytest.raises(ValidationError):
        LLMResult[_Color](
            value=_Color(name="x"),
            model_id="m",
            prompt_version="v",
            cache_hit=False,
            latency_ms=1,
            extra=1,
        )  # type: ignore[call-arg]


def test_prompt_template_and_part_reject_unknown_fields() -> None:
    template = PromptTemplate(
        purpose=LLMPurpose.EXTRACTION, version="extraction/v1", system="s", user_template="u"
    )
    assert template.model_notes is None
    with pytest.raises(ValidationError):
        Part(mime_type="image/png", data=b"x", name="poster")  # type: ignore[call-arg]
