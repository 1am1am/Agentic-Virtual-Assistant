"""Records fake-LLM fixtures into tests/fixtures/llm/<purpose>/<digest>.json.

Owner: M3 | Layer: edge | Status: implemented (extraction and ĐRL tagger)
Composition root / edge code.
Module doc: docs/modules/M03_AI_Quality_and_Safety.md §10; docs/planning/03 §3 ("Fake LLM returns
recorded outputs from tests/fixtures/llm/<purpose>/<sha>.json; record with
scripts/record_llm_fixture.py").

    uv run python scripts/record_llm_fixture.py --golden G001 G022
    uv run python scripts/record_llm_fixture.py --golden all
    uv run python scripts/record_llm_fixture.py --text data/demo/inputs/a.txt --reference-date 2026-11-20
    uv run python scripts/record_llm_fixture.py --tagger-from-json reports/eval/2026-11-23_extraction_v1.json

How: the real code path (M2 `extract()`, M5 `tag_activity`) runs in `fake` mode, so the fixture
is named by exactly the digest the fake LLM will look up. The answer itself comes from a second
gateway in `--source-mode` (`replay` by default: the LLM cache of an earlier real run, no quota;
`real` calls Gemini for cache misses). Each answer is validated by its schema before it is saved.

Only public announcement text goes in (golden items or files you pass); no student data or
calendar data (IO-60). The database is needed (active regulation, LLM cache, call logs); nothing
of the run is kept: extract()'s rows stay in memory and the session is rolled back.
"""

import argparse
import hashlib
import json
import sys
from datetime import date
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pydantic import BaseModel  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.contracts.drl import TaggerOutputLLM  # noqa: E402
from app.contracts.enums import (  # noqa: E402
    FetchStatus,
    InputType,
    LLMPurpose,
    RawStatus,
)
from app.contracts.extraction import ExtractionOutputLLM  # noqa: E402
from app.contracts.ingestion import RawAnnouncementDTO  # noqa: E402
from app.core.errors import LLMOutputInvalidError, LLMUnavailableError  # noqa: E402
from app.llm.fake import FIXTURES_DIR, FakeLLM, FakeRequest, save_fixture_response  # noqa: E402
from app.llm.gateway import Gateway  # noqa: E402
from app.modules.drl.regulation import get_active_regulation  # noqa: E402

# M5 approved on 24/11/2026 that M3's scripts call the tagger directly (see scripts/run_eval.py).
from app.modules.drl.tagger import tag_activity  # noqa: E402
from app.modules.extraction.service import extract  # noqa: E402
from app.modules.quality.drl_eval import activity_dto, drl_cases, predicted_activity  # noqa: E402
from app.modules.quality.extraction_eval import ExtractionRun, golden_raw  # noqa: E402
from app.modules.quality.golden import load_items  # noqa: E402
from scripts.run_eval import RunCapture, llm_mode, open_session  # noqa: E402

SCHEMAS: dict[LLMPurpose, type[BaseModel]] = {
    LLMPurpose.EXTRACTION: ExtractionOutputLLM,
    LLMPurpose.DRL_TAGGER: TaggerOutputLLM,
}


class Recorder:
    """Fake-LLM answer factory: asks the source gateway, saves the answer under the fake digest."""

    def __init__(self, source_mode: str, fixtures_dir: Path, source: Gateway | None = None):
        settings = get_settings().model_copy(update={"llm_mode": source_mode})
        self._source = source or Gateway(settings_provider=lambda: settings)
        self._fixtures_dir = fixtures_dir
        self.saved: list[Path] = []
        self.failed: list[str] = []

    def answer(self, request: FakeRequest) -> BaseModel:
        schema = SCHEMAS[request.purpose]
        try:
            result = self._source.generate_structured(
                purpose=request.purpose,
                prompt_version=request.prompt_version or "",
                system_instruction=request.system_instruction,
                user_content=request.user_content,
                schema=schema,
            )
        except (LLMUnavailableError, LLMOutputInvalidError):
            self.failed.append(f"{request.purpose.value}:{request.input_digest[:12]}")
            raise
        self.saved.append(
            save_fixture_response(
                request.purpose, request.input_digest, result.value, fixtures_dir=self._fixtures_dir
            )
        )
        return result.value

    def register(self) -> None:
        for purpose in SCHEMAS:
            FakeLLM.register(purpose, None, self.answer)


def text_raw(path: Path, reference_date: date) -> RawAnnouncementDTO:
    """The raw announcement for a text file (pasted text, no submitter, stable id per content)."""
    text = path.read_text(encoding="utf-8")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return RawAnnouncementDTO(
        id=uuid5(NAMESPACE_URL, f"campusquest-fixture:{digest}"),
        input_type=InputType.TEXT,
        submitted_by=None,
        url=None,
        raw_text=text,
        content_hash=digest,
        reference_date=reference_date,
        fetch_status=FetchStatus.NOT_APPLICABLE,
        status=RawStatus.PROCESSING,
    )


def record(args: argparse.Namespace) -> Recorder:
    """Run the selected inputs through the real code path in fake mode with the recorder."""
    recorder = Recorder(args.source_mode, args.fixtures_dir)
    items = load_items()
    by_id = {item.id: item for item in items}
    with llm_mode("fake"):
        session = open_session()
        if session is None:
            raise SystemExit(
                "Recording needs the database (active regulation, LLM cache and call logs): "
                "start it with `docker compose up -d --wait db`, then `uv run alembic upgrade head`."
            )
        FakeLLM.clear()
        recorder.register()
        try:
            capture = RunCapture(session)
            if args.golden:
                selected = items if args.golden == ["all"] else [by_id[i] for i in args.golden]
                for item in selected:
                    extract(capture, golden_raw(item))  # type: ignore[arg-type]
            for path in args.text:
                extract(capture, text_raw(path, args.reference_date))  # type: ignore[arg-type]
            if args.tagger_from_json:
                regulation = get_active_regulation(session)
                if regulation is None:
                    raise SystemExit("No active regulation: the tagger needs one.")
                data = json.loads(args.tagger_from_json.read_text(encoding="utf-8"))
                results = {
                    run.item_id: run.result
                    for run in (ExtractionRun.model_validate(raw) for raw in data["runs"])
                }
                for case in drl_cases(items):
                    result = results.get(case.item_id)
                    matched = (
                        predicted_activity(by_id[case.item_id], result, case.activity)
                        if result
                        else None
                    )
                    if matched is not None:
                        tag_activity(activity_dto(case.item_id, case.activity, matched), regulation)
        finally:
            FakeLLM.clear()
            session.rollback()
            session.close()
    return recorder


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record fake-LLM fixtures (docs/planning/03 §3).")
    parser.add_argument("--golden", nargs="+", default=[], help="golden item ids, or 'all'")
    parser.add_argument("--text", nargs="+", type=Path, default=[], help="announcement text files")
    parser.add_argument(
        "--reference-date",
        type=date.fromisoformat,
        default=None,
        help="publication date of the --text files (YYYY-MM-DD; year inference uses it)",
    )
    parser.add_argument(
        "--tagger-from-json",
        type=Path,
        default=None,
        help="record ĐRL tagger answers for the labelled activities of this extraction report",
    )
    parser.add_argument("--source-mode", choices=["replay", "real"], default="replay")
    parser.add_argument("--fixtures-dir", type=Path, default=FIXTURES_DIR)
    args = parser.parse_args(argv)
    if not (args.golden or args.text or args.tagger_from_json):
        parser.error("give --golden, --text or --tagger-from-json")
    if args.text and args.reference_date is None:
        parser.error("--text needs --reference-date")
    unknown = [i for i in args.golden if i != "all" and i not in {x.id for x in load_items()}]
    if unknown:
        parser.error(f"unknown golden ids: {', '.join(unknown)}")

    recorder = record(args)
    for path in recorder.saved:
        print(f"saved {path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path}")
    if recorder.failed:
        print(
            f"{len(recorder.failed)} call(s) had no answer from the {args.source_mode} source "
            f"(in replay: not cached; run once with --source-mode real): "
            + ", ".join(recorder.failed),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
