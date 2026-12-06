"""Read and validate regulation YAML before persistence.

Owner: M4 | Layer: L1
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

import hashlib
import re
import unicodedata
import warnings
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Literal, Self
from uuid import UUID

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode, ScalarNode

from app.config import AppEnv, get_settings
from app.contracts.drl import CategoryDTO, RegulationDTO, RuleConditions, RuleDTO
from app.contracts.enums import RegulationStatus
from app.contracts.events import RegulationActivated
from app.core import timeutil
from app.core.errors import InvalidStateError, NotFoundError
from app.core.errors import ValidationError as AppValidationError
from app.core.events import publish
from app.models.regulation import DrlCategory, DrlRule, RegulationVersion


class _LoaderSettings(BaseSettings):
    """M4-owned flags until M1 adds them to the central settings."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    allow_test_regulation: bool = False


def _normalize_alias(text: str) -> str:
    normalized = unicodedata.normalize("NFC", text.lower())
    normalized = re.sub(r"[\W_]+", " ", normalized).strip()
    normalized = re.sub(r"^tc(?=\s|[0-9]+$|[iv]+$)", "tiêu chí ", normalized)
    words = normalized.split()
    if words:
        words[-1] = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5"}.get(words[-1], words[-1])
    return " ".join(words)


def _require_text(value: str) -> str:
    if not value.strip():
        raise ValueError("Không được bỏ trống.")
    return value


def _require_storable_points(value: object) -> object:
    """Reject values that overflow or round in PostgreSQL NUMERIC(5,2)."""
    if type(value) not in (int, float, Decimal):
        return value  # Let the strict field report non-numeric input.
    points = Decimal(str(value))
    if not points.is_finite() or points < 0:
        return value  # The field reports the finite/nonnegative requirement.
    if points > Decimal("999.99") or points != points.quantize(Decimal("0.01")):
        raise ValueError("Điểm phải nằm trong khoảng 0–999.99 và có tối đa hai chữ số thập phân.")
    return value


_Text = Annotated[str, AfterValidator(_require_text)]
_Points = Annotated[
    float, Field(strict=True, allow_inf_nan=False, ge=0), BeforeValidator(_require_storable_points)
]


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
    roles_any: list[Literal["participant", "volunteer", "organizer", "competitor", "other"]] = (
        Field(default_factory=list)
    )
    formats_any: list[Literal["offline", "online", "hybrid"]] = Field(default_factory=list)
    organizer_levels_any: list[Literal["university", "faculty", "class", "external", "unknown"]] = (
        Field(default_factory=list)
    )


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
                raise ValueError(f"Quy tắc {rule.code} dùng nhóm không tồn tại: {rule.category}.")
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
    def construct_decimal(self, node: ScalarNode) -> Decimal | float:
        """Keep the source precision of decimal points until the model validates them."""
        token = self.construct_scalar(node).replace("_", "")
        if ":" in token or token.lstrip("+-").lower() in {".inf", ".nan"}:
            return self.construct_yaml_float(node)
        try:
            return Decimal(token)
        except InvalidOperation as error:
            raise ConstructorError(
                None, None, "Số thập phân không hợp lệ.", node.start_mark
            ) from error

    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[str, object]:
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ConstructorError(None, None, "Tên trường phải là chữ.", key_node.start_mark)
            if key in result:
                raise ConstructorError(None, None, f"Trùng trường {key}.", key_node.start_mark)
            result[key] = self.construct_object(value_node, deep=deep)
        return result


_RegulationYamlLoader.add_constructor(
    "tag:yaml.org,2002:float", _RegulationYamlLoader.construct_decimal
)


def read_regulation_file(path: Path) -> RegulationFile:
    """Read UTF-8 YAML, validate it, and warn about suspicious rule data."""
    _, regulation = _read_regulation(path)
    return regulation


def _read_regulation(path: Path) -> tuple[bytes, RegulationFile]:
    content = path.read_bytes()
    regulation = parse_regulation_yaml(content.decode("utf-8-sig"))
    _warn_about_regulation(regulation)
    return content, regulation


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
            (field, frozenset(values)) for field, values in rule.conditions.model_dump().items()
        )
        key = (rule.category, conditions)
        previous = rule_codes.setdefault(key, rule.code)
        if previous != rule.code:
            warnings.warn(
                f"Quy tắc {rule.code} và {previous} có cùng điều kiện trong nhóm {rule.category}.",
                stacklevel=3,
            )


def _lock_versions(db: Session) -> None:
    """Serialize loads/activations across processes, including an initially empty table."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": 4042026})


def _activation_guard(is_test: bool, approved_by: str | None) -> None:
    if is_test:
        app_env = get_settings().app_env
        if app_env == AppEnv.PRODUCTION:
            raise AppValidationError(
                "Không được kích hoạt quy chế TEST trong môi trường production."
            )
        if app_env == AppEnv.DEMO and not _LoaderSettings().allow_test_regulation:
            raise AppValidationError(
                "Không được kích hoạt quy chế TEST trong demo khi ALLOW_TEST_REGULATION=false."
            )
    elif not approved_by or not approved_by.strip():
        raise AppValidationError("Cần ghi người đồng duyệt M4 và M5 trước khi kích hoạt quy chế.")


def _activate(db: Session, version: RegulationVersion) -> None:
    _activation_guard(version.is_test_fixture, version.approved_by)
    if version.status == RegulationStatus.ACTIVE:
        return
    db.execute(
        update(RegulationVersion)
        .where(RegulationVersion.status == RegulationStatus.ACTIVE)
        .values(status=RegulationStatus.ARCHIVED)
    )
    # Flush the archive before the new active row to respect the partial unique index.
    db.flush()
    version.status = RegulationStatus.ACTIVE
    version.activated_at = timeutil.now()
    db.flush()
    publish(db, RegulationActivated(regulation_version_id=version.id))


def _validate_persistable_features(regulation: RegulationFile) -> None:
    """Refuse metadata the current frozen schema cannot preserve, rather than drop it.

    Both checked-in YAMLs declare exactly the features used in their rules. A future
    YAML with additional vocabulary needs M1's approved metadata column first.
    """
    used = {
        feature
        for rule in regulation.rules
        for feature in [*rule.conditions.features_all, *rule.conditions.features_any]
    }
    if set(regulation.features) != used:
        raise AppValidationError(
            "Chưa thể lưu features không được dùng trong điều kiện luật. "
            "Cần M1 bổ sung cột metadata quy chế trước khi nạp bản này."
        )


def load_regulation_file(db: Session, path: Path, *, activate: bool, approved_by: str) -> UUID:
    """[script] Validate and store immutable YAML; commit once, then dispatch activation.

    Repeating the same code and SHA is idempotent. A changed file must use a new code;
    existing rules and historical evaluations are never overwritten.
    """
    content, regulation = _read_regulation(path)
    if b"# VERIFY" in content:
        raise AppValidationError("Bản nháp còn dấu # VERIFY; hãy hoàn tất đối chiếu trước khi nạp.")
    _validate_persistable_features(regulation)
    approval = approved_by.strip() or None
    if activate:
        _activation_guard(regulation.is_test_fixture, approval)
    digest = hashlib.sha256(content).hexdigest()
    try:
        _lock_versions(db)
        version = db.scalar(
            select(RegulationVersion)
            .where(RegulationVersion.code == regulation.code)
            .execution_options(populate_existing=True)
        )
        if version is not None:
            if version.file_sha256 != digest:
                raise InvalidStateError(
                    "Mã phiên bản đã tồn tại với nội dung khác. Hãy dùng mã mới."
                )
            if approval is not None and version.approved_by != approval:
                version.approved_by = approval
        else:
            version = RegulationVersion(
                code=regulation.code,
                name=regulation.name,
                is_test_fixture=regulation.is_test_fixture,
                document_reference=regulation.document_reference,
                term_scope=regulation.term_scope,
                effective_from=regulation.effective_from,
                effective_to=regulation.effective_to,
                status=RegulationStatus.DRAFT,
                # The CLI caller supplies approval; never inherit an AI-written sign-off.
                approved_by=approval,
                file_sha256=digest,
            )
            db.add(version)
            db.flush()
            categories = {}
            for position, item in enumerate(regulation.categories, start=1):
                category = DrlCategory(
                    regulation_version_id=version.id,
                    code=item.code,
                    name=item.name,
                    max_points=item.max_points,
                    aliases=item.aliases,
                    position=position,
                )
                db.add(category)
                categories[item.code] = category
            db.flush()
            for item in regulation.rules:
                conditions = item.conditions.model_dump(mode="json")
                db.add(
                    DrlRule(
                        regulation_version_id=version.id,
                        category_id=categories[item.category].id,
                        code=item.code,
                        description=item.description,
                        conditions=conditions,
                        points_min=item.points_min,
                        points_max=item.points_max,
                        per_term_cap=item.per_term_cap,
                        citation=item.citation,
                        source_text=item.source_text,
                        specificity=sum(bool(values) for values in conditions.values()),
                    )
                )
            db.flush()
        if activate:
            _activate(db, version)
        version_id = version.id
        db.commit()
        return version_id
    except Exception:
        db.rollback()
        raise


def activate_version(db: Session, regulation_version_id: UUID) -> None:
    """[script] Activate a stored version and commit before dispatching its event."""
    try:
        _lock_versions(db)
        version = db.get(RegulationVersion, regulation_version_id, populate_existing=True)
        if version is None:
            raise NotFoundError()
        _activate(db, version)
        db.commit()
    except Exception:
        db.rollback()
        raise


def get_regulation(db: Session, regulation_version_id: UUID) -> RegulationDTO:
    """[service] Return persisted rules, including archived versions, as frozen DTOs.

    Until M1 approves a vocabulary column, the loader accepts only vocabulary fully
    represented in the stored rule conditions, so reconstruction loses no feature.
    """
    version = db.get(RegulationVersion, regulation_version_id)
    if version is None:
        raise NotFoundError()
    categories = list(
        db.scalars(
            select(DrlCategory)
            .where(DrlCategory.regulation_version_id == version.id)
            .order_by(DrlCategory.position, DrlCategory.code)
        )
    )
    codes = {category.id: category.code for category in categories}
    rules = [
        RuleDTO(
            id=rule.id,
            code=rule.code,
            category_code=codes[rule.category_id],
            description=rule.description,
            conditions=RuleConditions.model_validate(rule.conditions),
            points_min=rule.points_min,
            points_max=rule.points_max,
            per_term_cap=rule.per_term_cap,
            citation=rule.citation,
            source_text=rule.source_text,
            specificity=rule.specificity,
        )
        for rule in db.scalars(
            select(DrlRule)
            .where(DrlRule.regulation_version_id == version.id)
            .order_by(DrlRule.code)
        )
    ]
    return RegulationDTO(
        id=version.id,
        code=version.code,
        name=version.name,
        is_test_fixture=version.is_test_fixture,
        term_scope=version.term_scope,
        categories=[
            CategoryDTO(
                code=category.code,
                name=category.name,
                max_points=category.max_points,
                position=category.position,
            )
            for category in categories
        ],
        rules=rules,
        features=sorted(
            {
                feature
                for rule in rules
                for feature in [*rule.conditions.features_all, *rule.conditions.features_any]
            }
        ),
        total_max=sum(float(category.max_points) for category in categories),
    )


def get_active_regulation(db: Session) -> RegulationDTO | None:
    """[service] Resolve the active ID on every call, avoiding stale versions after a switch."""
    version_id = db.scalar(
        select(RegulationVersion.id).where(RegulationVersion.status == RegulationStatus.ACTIVE)
    )
    return get_regulation(db, version_id) if version_id is not None else None


def list_category_refs(db: Session, regulation_version_id: UUID) -> list[tuple[UUID, str, str]]:
    """Return ``(id, code, name)`` tuples for all categories of a regulation version."""
    rows = db.scalars(
        select(DrlCategory)
        .where(DrlCategory.regulation_version_id == regulation_version_id)
        .order_by(DrlCategory.position, DrlCategory.code)
    ).all()
    return [(c.id, c.code, c.name) for c in rows]
