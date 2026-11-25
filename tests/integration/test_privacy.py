"""Privacy suite: no personal data reaches the LLM (IO-10, IO-57, spec §6.7, AGENTS.md §4.3).

Owner: M3 | Layer: test
Two checks:
1. Payloads: every flow that calls the gateway today runs with the fake LLM while the DTOs it gets
   carry personal values (user ids, emails, names, confirmation data). `capture_gateway_payloads`
   records each prompt and the test asserts that no personal value is in it.
2. Call sites (static): only the modules listed in Module_IO_Rules §11 import the gateway or name
   an `LLMPurpose`, and each only for its own purposes.
No database, network or Gemini key: the gateway runs in fake mode with in-memory stores.
When a new flow calls the LLM, its owner adds a test here (M3 reviews it).
"""

import ast
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, create_autospec
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.contracts.activity import ActivityDTO, FieldChange
from app.contracts.drl import CategoryDTO, RegulationDTO, TaggerOutputLLM
from app.contracts.enums import (
    ActivityField,
    FetchStatus,
    InputType,
    LLMPurpose,
    OrganizerLevel,
    RawStatus,
    TermScope,
)
from app.contracts.extraction import ExtractionOutputLLM
from app.contracts.ingestion import RawAnnouncementDTO
from app.core.errors import LLMOutputInvalidError, LLMUnavailableError
from app.llm import gateway
from app.llm.fake import FakeLLM
from app.llm.logging import GatewayPayload
from app.modules.catalog.embeddings import embed_activity
from app.modules.catalog.summary import generate_change_summary
from app.modules.drl import regulation as regulation_module
from app.modules.drl.tagger import tag_activity
from app.modules.extraction.service import extract

REPO_ROOT = Path(__file__).resolve().parents[2]

# Module_IO_Rules §11 (+ §10.4 P1 regulation passages): unit → LLM purposes it may use.
ALLOWED_PURPOSES: dict[str, frozenset[str]] = {
    "extraction": frozenset({"EXTRACTION"}),
    "drl.service": frozenset({"DRL_TAGGER"}),
    "catalog": frozenset({"EMBEDDING", "CHANGE_SUMMARY"}),
    "drl.regulation": frozenset({"REGULATION_DRAFT", "EMBEDDING"}),
    "recommendation": frozenset({"EMBEDDING"}),
    "profile": frozenset({"TIMETABLE"}),
    "ingestion": frozenset({"POSTER"}),
}
DRL_REGULATION_FILES = frozenset({"regulation", "regulation_loader", "retrieval"})
SUBMISSION_TEXT = (
    "THÔNG BÁO: Ngày hội Hiến máu tình nguyện, 07:30 Chủ nhật 21/11/2026 tại sảnh nhà I, "
    "227 Nguyễn Văn Cừ. Sinh viên tham gia được cộng 5 điểm rèn luyện tiêu chí 3."
)


def personal_values(users: Iterable, *extra: object) -> list[str]:
    """Strings that must never appear in a prompt: ids, emails and names of every user."""
    values = []
    for fixture_user in users:
        user = fixture_user.user
        values += [str(user.id), user.email, user.display_name or ""]
    values += [str(value) for value in extra]
    return [value for value in values if value]


def leaks(payloads: list[GatewayPayload], values: list[str]) -> list[str]:
    """Every (purpose, value) pair where a personal value occurs in a prompt.

    >>> p = GatewayPayload(purpose=LLMPurpose.EXTRACTION, user_content="mail sv1@example.com", mode="fake")
    >>> leaks([p], ["sv1@example.com", "sv2@example.com"])
    ['extraction: sv1@example.com']
    """
    found = []
    for payload in payloads:
        text = f"{payload.system_instruction}\n{payload.user_content}".casefold()
        found += [f"{payload.purpose.value}: {v}" for v in values if v.casefold() in text]
    return found


def regulation_dto() -> RegulationDTO:
    return RegulationDTO(
        id=uuid4(),
        code="TEST-PRIVACY",
        name="Quy định thử",
        is_test_fixture=True,
        term_scope=TermScope.SEMESTER,
        categories=[
            CategoryDTO(code="C3", name="Hoạt động chính trị - xã hội", max_points=20.0, position=3)
        ],
        rules=[],
        features=["blood_donation", "volunteer"],
        total_max=100.0,
    )


@pytest.fixture
def stub_db(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """extract() only adds and flushes one ExtractionRun; no database is needed for the prompt."""
    session = create_autospec(Session, instance=True)
    session.flush.side_effect = lambda: setattr(session.add.call_args.args[0], "id", uuid4())
    monkeypatch.setattr(regulation_module, "get_active_regulation", Mock(return_value=None))
    return session


# --- 1. payloads ---------------------------------------------------------------------------


def test_extraction_prompt_has_no_submitter_data(
    fake_llm, capture_gateway_payloads, stub_db, fixture_users
) -> None:
    submitter = fixture_users["sv2"].user
    FakeLLM.register(
        LLMPurpose.EXTRACTION,
        None,
        ExtractionOutputLLM(
            is_activity=False, detection_reason="Không phải hoạt động", activities=[]
        ),
    )
    raw = RawAnnouncementDTO(
        id=uuid4(),
        input_type=InputType.TEXT,
        submitted_by=submitter.id,
        url=None,
        raw_text=SUBMISSION_TEXT,
        content_hash="0" * 64,
        reference_date=datetime(2026, 11, 14, tzinfo=UTC).date(),
        fetch_status=FetchStatus.NOT_APPLICABLE,
        status=RawStatus.PROCESSING,
    )
    extract(stub_db, raw)
    payloads = [p for p in capture_gateway_payloads if p.purpose is LLMPurpose.EXTRACTION]
    assert payloads, "extract() did not call the gateway"
    assert "Hiến máu" in payloads[0].user_content  # the public announcement is sent
    assert leaks(payloads, personal_values(fixture_users.values(), raw.id)) == []


def test_drl_tagger_prompt_has_no_creator_or_confirmer(
    fake_llm, capture_gateway_payloads, fixture_users, fixture_activities
) -> None:
    activity: ActivityDTO = fixture_activities["user_confirmed_fields"]
    assert activity.created_by and activity.confirmed_by and activity.confirmed_at
    FakeLLM.register(
        LLMPurpose.DRL_TAGGER,
        None,
        TaggerOutputLLM(features=[], organizer_level=OrganizerLevel.FACULTY, evidence=[]),
    )
    tag_activity(activity, regulation_dto())
    payloads = [p for p in capture_gateway_payloads if p.purpose is LLMPurpose.DRL_TAGGER]
    assert payloads, "tag_activity() did not call the gateway"
    assert activity.title in payloads[0].user_content
    private = personal_values(
        fixture_users.values(), activity.id, activity.confirmed_at.isoformat(), "field_sources"
    )
    assert leaks(payloads, private) == []


def test_embedding_input_is_title_and_summary_only(
    fake_llm, capture_gateway_payloads, fixture_users, fixture_activities
) -> None:
    activity: ActivityDTO = fixture_activities["user_confirmed_fields"]
    vector = embed_activity(
        activity.title,
        activity.summary,
        embed_texts=gateway.embed_texts,
        unavailable_errors=(LLMUnavailableError,),
    )
    assert vector is not None
    payloads = [p for p in capture_gateway_payloads if p.purpose is LLMPurpose.EMBEDDING]
    assert [p.user_content for p in payloads] == [f"{activity.title} — {activity.summary}"]
    assert leaks(payloads, personal_values(fixture_users.values(), activity.id)) == []


def test_change_summary_prompt_has_field_values_only(
    fake_llm, capture_gateway_payloads, fixture_users
) -> None:
    FakeLLM.register(LLMPurpose.CHANGE_SUMMARY, None, "Địa điểm đổi sang Phòng I.23.")
    summary = generate_change_summary(
        [FieldChange(field=ActivityField.LOCATION, old="Sảnh nhà I", new="Phòng I.23")],
        field_labels={ActivityField.LOCATION: "Địa điểm"},
        enabled=True,
        generate_text=gateway.generate_text,
        system_instruction="Tóm tắt thay đổi bằng tiếng Việt.",
        llm_errors=(LLMUnavailableError, LLMOutputInvalidError),
    )
    assert summary
    payloads = [p for p in capture_gateway_payloads if p.purpose is LLMPurpose.CHANGE_SUMMARY]
    assert payloads, "generate_change_summary() did not call the gateway"
    assert leaks(payloads, personal_values(fixture_users.values())) == []


def test_the_leak_check_catches_a_planted_leak(
    fake_llm, capture_gateway_payloads, fixture_users, fixture_activities, monkeypatch
) -> None:
    """Proof that the suite fails when a prompt builder copies a private field."""
    from app.modules.drl import tagger

    original = tagger.build_tagger_payload
    monkeypatch.setattr(
        tagger,
        "build_tagger_payload",
        lambda activity, reg: original(activity, reg) + f"\ncreated_by: {activity.created_by}",
    )
    FakeLLM.register(
        LLMPurpose.DRL_TAGGER,
        None,
        TaggerOutputLLM(features=[], organizer_level=OrganizerLevel.FACULTY, evidence=[]),
    )
    tag_activity(fixture_activities["user_confirmed_fields"], regulation_dto())
    assert leaks(capture_gateway_payloads, personal_values(fixture_users.values())) == [
        f"drl_tagger: {fixture_users['sv2'].user.id}"
    ]


# --- 2. call sites (static) ----------------------------------------------------------------


def _unit(path: Path) -> str:
    package = path.parent.name
    if package == "drl":
        return "drl.regulation" if path.stem in DRL_REGULATION_FILES else "drl.service"
    return package


def llm_use(path: Path) -> tuple[bool, set[str]]:
    """(imports the gateway, LLMPurpose members named) of one source file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imports_gateway = any(
        (isinstance(node, ast.ImportFrom) and node.module in {"app.llm.gateway", "app.llm"})
        or (isinstance(node, ast.Import) and any(a.name == "app.llm.gateway" for a in node.names))
        for node in ast.walk(tree)
    )
    purposes = {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "LLMPurpose"
    }
    return imports_gateway, purposes


def call_site_problems(files: Iterable[Path]) -> list[str]:
    problems = []
    for path in files:
        unit = _unit(path)
        imports_gateway, purposes = llm_use(path)
        allowed = ALLOWED_PURPOSES.get(unit, frozenset())
        rel = path.relative_to(REPO_ROOT)
        if imports_gateway and unit not in ALLOWED_PURPOSES:
            problems.append(f"{rel}: {unit} may not call the LLM (IO-57 §11)")
        for purpose in sorted(purposes - allowed):
            problems.append(f"{rel}: {unit} may not use LLMPurpose.{purpose} (IO-57 §11)")
    return problems


def test_only_allowed_modules_use_the_llm() -> None:
    files = sorted((REPO_ROOT / "app" / "modules").glob("*/*.py"))
    assert call_site_problems(files) == []


def test_call_site_check_catches_a_new_caller(tmp_path: Path) -> None:
    fake = REPO_ROOT / "app" / "modules" / "tracker" / "__privacy_probe__.py"
    code = "from app.llm.gateway import generate_text\nfrom app.contracts.enums import LLMPurpose\nX = LLMPurpose.EXTRACTION\n"
    with pytest.MonkeyPatch.context() as mp:
        original = Path.read_text
        mp.setattr(
            Path,
            "read_text",
            lambda self, *a, **k: code if self == fake else original(self, *a, **k),
        )
        problems = call_site_problems([fake])
    assert any("tracker may not call the LLM" in p for p in problems)
    assert any("LLMPurpose.EXTRACTION" in p for p in problems)
