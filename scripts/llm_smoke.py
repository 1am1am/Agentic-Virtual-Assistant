"""End-to-end smoke test of the LLM gateway against the real provider APIs (DEV-07). Not part of CI.

Owner: M1 | Layer: edge (script) | Status: implemented (T1.6)
Run from the repo root after putting GEMINI_API_KEY, GEMINI_MODEL and GEMINI_EMBED_MODEL in `.env`:

    uv run python scripts/llm_smoke.py --provider gemini

For TypeSafe, configure TYPESAFE_API_KEY and run:

    uv run python scripts/llm_smoke.py --provider jev --check-config
    uv run python scripts/llm_smoke.py --provider jev

LLM_MODE is forced to ``real`` for this run. Cache and call log are in memory (no database needed).
The script prints check results, timings and token counts only: never the key, never prompt text.
Exit code 0 means every check passed. Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import argparse
import math
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings, get_settings  # noqa: E402
from app.contracts.enums import LLMPurpose  # noqa: E402
from app.contracts.extraction import ExtractionOutputLLM  # noqa: E402
from app.core.errors import AppError  # noqa: E402
from app.core.timeutil import now, to_local  # noqa: E402
from app.llm import gateway  # noqa: E402
from app.llm.cache import MemoryCacheStore  # noqa: E402
from app.llm.logging import MemoryCallLogStore  # noqa: E402
from app.llm.prompts import load_prompt, render_user  # noqa: E402
from app.llm.typesafe import NoulAnswer  # noqa: E402
from app.modules.quality.guardrails import wrap_untrusted  # noqa: E402

# Synthetic public-style announcement (no real person or event).
SAMPLE_ANNOUNCEMENT = (
    "THÔNG BÁO: Khoa Công nghệ thông tin tổ chức workshop 'Python cho người mới bắt đầu' "
    "vào lúc 14:00 ngày 28/11/2026 tại phòng F102, cơ sở Nguyễn Văn Cừ. "
    "Sinh viên đăng ký tại https://example.com/dang-ky trước ngày 26/11/2026. "
    "Hoạt động được cộng 3 điểm rèn luyện."
)
EMBED_TEXTS = [
    "Workshop lập trình Python cho sinh viên",
    "Hội thảo lập trình Python cho người mới",
    "Hiến máu nhân đạo mùa hè xanh",
]


def cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity of two vectors.

    >>> cosine([1.0, 0.0], [1.0, 0.0])
    1.0
    """
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


def run_smoke(
    settings: Settings, *, client_factory: Callable[[Settings], Any] | None = None
) -> int:
    """Run the checks through the PUBLIC gateway functions; return the number of failed checks.

    `client_factory` is for tests (a scripted client); the real run leaves it None.
    """
    failures = 0

    def check(label: str, ok: bool, detail: str = "") -> None:
        nonlocal failures
        failures += 0 if ok else 1
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f" - {detail}" if detail else ""))

    status = gateway.llm_status(settings)
    check(
        "settings are complete (key, model, embed model)", status == "ok", f"llm status = {status}"
    )
    if status != "ok":
        print("Fill GEMINI_API_KEY, GEMINI_MODEL and GEMINI_EMBED_MODEL in .env and retry.")
        return failures

    logs = MemoryCallLogStore()
    kwargs: dict[str, Any] = {"client_factory": client_factory} if client_factory else {}
    gateway.set_gateway(
        gateway.Gateway(
            settings_provider=lambda: settings, cache=MemoryCacheStore(), logs=logs, **kwargs
        )
    )
    try:
        template = load_prompt(LLMPurpose.EXTRACTION, "extraction/v1")
        user_content = render_user(
            template,
            reference_date=to_local(now()).date().isoformat(),
            content=SAMPLE_ANNOUNCEMENT,
        )

        def extract() -> gateway.LLMResult[ExtractionOutputLLM]:
            return gateway.generate_structured(
                purpose=LLMPurpose.EXTRACTION,
                prompt_version=template.version,
                system_instruction=template.system,
                user_content=user_content,
                schema=ExtractionOutputLLM,
            )

        first = extract()
        activities = first.value.model_dump(mode="json")["activities"]
        check(
            "extraction: schema-valid output",
            first.value.is_activity and len(activities) >= 1,
            f"{len(activities)} activity, model {first.model_id}, {first.latency_ms} ms",
        )
        if activities:
            shown = {k: activities[0].get(k) for k in ("title", "format", "overall_start")}
            print(f"       first activity: {shown}")
        check("extraction: first call is not a cache hit", not first.cache_hit)
        second = extract()
        check(
            "extraction: second identical call is a cache hit",
            second.cache_hit and second.value == first.value,
            f"{second.latency_ms} ms",
        )

        vectors = gateway.embed_texts(EMBED_TEXTS, task="similarity")
        check(
            "embeddings: 768 dimensions each",
            len(vectors) == len(EMBED_TEXTS) and all(len(v) == 768 for v in vectors),
        )
        check(
            "embeddings: L2-normalized",
            all(math.isclose(math.sqrt(sum(x * x for x in v)), 1.0, rel_tol=1e-6) for v in vectors),
        )
        related, unrelated = cosine(vectors[0], vectors[1]), cosine(vectors[0], vectors[2])
        check(
            "embeddings: related texts are closer than unrelated ones",
            related > unrelated,
            f"cosine {related:.3f} vs {unrelated:.3f}",
        )
        again = gateway.embed_texts(EMBED_TEXTS, task="similarity")
        check(
            "embeddings: second identical call is served from the cache",
            again == vectors and logs.entries[-1].cache_hit,
        )
    except AppError as exc:
        check("gateway call", False, f"{exc.code}: {exc.message_vi}")
    finally:
        gateway.reset_gateway()

    _print_call_log(logs)
    return failures


def _print_call_log(logs: MemoryCallLogStore) -> None:
    print("\nCall log (content-free):")
    for entry in logs.entries:
        print(
            f"  {entry.purpose.value:<11} {entry.model_id:<32} {entry.status.value:<14} "
            f"cache_hit={entry.cache_hit!s:<5} {entry.latency_ms:>6} ms "
            f"tokens in/out={entry.input_tokens}/{entry.output_tokens} error={entry.error}"
        )


def run_jev_smoke(settings: Settings) -> int:
    """Check one real typed request and its cache hit without using an existing database."""
    selected = settings.model_copy(
        update={"extraction_provider": "jev", "jev_gemini_assist": False}
    )
    if gateway.llm_status(selected) != "ok":
        print("[FAIL] Fill TYPESAFE_API_KEY and set a pinned TYPESAFE_MODEL.")
        return 1
    logs = MemoryCallLogStore()
    client = gateway.Gateway(
        settings_provider=lambda: selected, cache=MemoryCacheStore(), logs=logs
    )
    state = wrap_untrusted(SAMPLE_ANNOUNCEMENT)
    questions = {
        "has_activity": {
            "type": "noul",
            "instructions": "Đoạn nguồn này có thông báo tổ chức hoạt động sinh viên không?",
        }
    }
    try:
        first = client.evaluate_jev(
            prompt_version="extraction/v1", state=state, questions=questions
        )
        second = client.evaluate_jev(
            prompt_version="extraction/v1", state=state, questions=questions
        )
    except AppError as exc:
        print(f"[FAIL] TypeSafe gateway call - {exc.code}: {exc.message_vi}")
        _print_call_log(logs)
        return 1

    answer = first.value.answers["has_activity"]
    valid = isinstance(answer, NoulAnswer) and answer.noul >= 0.8
    cached = not first.cache_hit and second.cache_hit and second.value == first.value
    print(f"[{'PASS' if valid else 'FAIL'}] TypeSafe typed decision - {first.model_id}")
    print(f"[{'PASS' if cached else 'FAIL'}] TypeSafe repeat cache hit")
    _print_call_log(logs)
    return int(not valid) + int(not cached)


def main(argv: list[str] | None = None) -> int:
    """Check configuration or run a live smoke test using the selected provider."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("gemini", "jev"))
    parser.add_argument("--check-config", action="store_true", help="Do not call an API")
    args = parser.parse_args(argv)
    settings = get_settings().model_copy(update={"llm_mode": "real"})
    selected = args.provider or settings.extraction_provider
    settings = settings.model_copy(update={"extraction_provider": selected})
    if args.check_config:
        status = gateway.llm_status(settings)
        print(f"{selected} configuration: {status}")
        return int(status != "ok")
    failures = run_jev_smoke(settings) if selected == "jev" else run_smoke(settings)
    print("\nRESULT:", "all checks passed" if failures == 0 else f"{failures} check(s) failed")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
