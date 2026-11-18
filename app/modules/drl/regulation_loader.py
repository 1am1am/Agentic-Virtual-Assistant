"""Read and validate regulation YAML before persistence.

Owner: M4 | Layer: L1
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

import warnings
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode

from app.modules.drl.regulation import _normalize_alias


def _require_text(value: str) -> str:
    if not value.strip():
        raise ValueError("Không được bỏ trống.")
    return value


_Text = Annotated[str, AfterValidator(_require_text)]
_Points = Annotated[float, Field(strict=True, allow_inf_nan=False, ge=0)]


class _YamlModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Category(_YamlModel):
    code: _Text
    name: _Text
    max_points: Annotated[_Points, Field(gt=0)]
    aliases: list[_Text] = Field(default_factory=list)

    @field_validator("aliases")
    @classmethod
    def normalize_aliases(cls, aliases: list[str]) -> list[str]:
        normalized = []
        for alias in aliases:
            cleaned = _normalize_alias(alias)
            if not cleaned:
                raise ValueError("Tên gọi khác phải có chữ hoặc số.")
            normalized.append(cleaned)
        return list(dict.fromkeys(normalized))


class _Conditions(_YamlModel):
    features_all: list[_Text] = Field(default_factory=list)
    features_any: list[_Text] = Field(default_factory=list)
    roles_any: list[
        Literal["participant", "volunteer", "organizer", "competitor", "other"]
    ] = Field(default_factory=list)
    formats_any: list[Literal["offline", "online", "hybrid"]] = Field(
        default_factory=list
    )
    organizer_levels_any: list[
        Literal["university", "faculty", "class", "external", "unknown"]
    ] = Field(default_factory=list)


class _Rule(_YamlModel):
    code: _Text
    category: _Text
    description: _Text
    conditions: _Conditions
    points_min: _Points | None = None
    points_max: _Points | None = None
    per_term_cap: _Points | None = None
    citation: _Text
    source_text: _Text

    @model_validator(mode="after")
    def check_point_range(self) -> Self:
        if (
            self.points_min is not None
            and self.points_max is not None
            and self.points_min > self.points_max
        ):
            raise ValueError("Điểm tối thiểu vượt điểm tối đa.")
        return self


class RegulationFile(_YamlModel):
    """Validated content of one regulation YAML file."""

    code: _Text
    name: _Text
    is_test_fixture: bool = Field(strict=True)
    document_reference: _Text
    term_scope: Literal["semester", "school_year"]
    effective_from: date
    effective_to: date | None = None
    approved_by: _Text | None = None
    features: list[_Text]
    categories: list[_Category] = Field(min_length=1)
    rules: list[_Rule]
    tag_feature_fallback: dict[_Text, list[_Text]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_references(self) -> Self:
        if self.effective_to is not None and self.effective_to < self.effective_from:
            raise ValueError("Ngày kết thúc hiệu lực sớm hơn ngày bắt đầu.")
        category_codes = {category.code for category in self.categories}
        if len(category_codes) != len(self.categories):
            raise ValueError("Trùng mã nhóm tiêu chí.")
        if len({rule.code for rule in self.rules}) != len(self.rules):
            raise ValueError("Trùng mã quy tắc.")

        features = set(self.features)
        for rule in self.rules:
            if rule.category not in category_codes:
                raise ValueError(
                    f"Quy tắc {rule.code} dùng nhóm không tồn tại: {rule.category}."
                )
            used = set(rule.conditions.features_all) | set(rule.conditions.features_any)
            _check_features(used, features, f"Quy tắc {rule.code}")
        for tag, fallback in self.tag_feature_fallback.items():
            _check_features(set(fallback), features, f"Nhãn dự phòng {tag}")
        return self


def _check_features(used: set[str], declared: set[str], context: str) -> None:
    missing = used - declared
    if missing:
        names = ", ".join(sorted(missing))
        raise ValueError(f"{context} dùng đặc trưng chưa khai báo: {names}.")


class _RegulationYamlLoader(yaml.SafeLoader):
    def construct_mapping(
        self, node: MappingNode, deep: bool = False
    ) -> dict[str, object]:
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ConstructorError(
                    None, None, "Tên trường phải là chữ.", key_node.start_mark
                )
            if key in result:
                raise ConstructorError(
                    None, None, f"Trùng trường {key}.", key_node.start_mark
                )
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def read_regulation_file(path: Path) -> RegulationFile:
    """Read UTF-8 YAML, validate it, and warn about suspicious rule data."""
    regulation = parse_regulation_yaml(path.read_text(encoding="utf-8-sig"))
    _warn_about_regulation(regulation)
    return regulation


def parse_regulation_yaml(content: str) -> RegulationFile:
    """Parse and validate one YAML document."""
    try:
        data = yaml.load(content, Loader=_RegulationYamlLoader)
    except ValueError as error:
        raise yaml.YAMLError(f"Giá trị YAML không hợp lệ: {error}") from error
    return RegulationFile.model_validate(data)


def _warn_about_regulation(regulation: RegulationFile) -> None:
    total = sum(Decimal(str(category.max_points)) for category in regulation.categories)
    if total != 100:
        warnings.warn(f"Tổng trần các nhóm là {total} điểm, khác 100.", stacklevel=3)

    rule_codes = {}
    for rule in regulation.rules:
        conditions = tuple(
            (field, frozenset(values))
            for field, values in rule.conditions.model_dump().items()
        )
        key = (rule.category, conditions)
        previous = rule_codes.setdefault(key, rule.code)
        if previous != rule.code:
            warnings.warn(
                f"Quy tắc {rule.code} và {previous} có cùng điều kiện trong nhóm {rule.category}.",
                stacklevel=3,
            )
