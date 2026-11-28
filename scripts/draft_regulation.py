"""Prepare a regulation draft for review, with an offline response for testing.

Owner: M4 | Layer: edge
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

import argparse
import re
import sys
import unicodedata
from collections.abc import Callable
from pathlib import Path

import yaml
from yaml.nodes import ScalarNode

from app.contracts.enums import LLMPurpose
from app.core.errors import AppError, LLMOutputInvalidError, LLMUnavailableError
from app.llm import gateway
from app.modules.drl.regulation_loader import RegulationFile, parse_regulation_yaml
from app.modules.quality.guardrails import prepare_untrusted_text, wrap_untrusted

PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "regulation_draft" / "v1.md"
STRUCTURED_PROMPT_PATH = PROMPT_PATH.with_name("v2.md")
_YAML_FENCE = re.compile(r"```(?:yaml|yml)?[ \t]*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)


class _DraftDumper(yaml.SafeDumper):
    def represent_str(self, data: str) -> ScalarNode:
        """Quote multiline strings so review markers stay outside YAML values."""
        style = '"' if data.splitlines() != [data] else None
        return self.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_DraftDumper.add_representer(str, _DraftDumper.represent_str)


def _prompt_messages(document: str, prompt_path: Path = PROMPT_PATH) -> tuple[str, str]:
    if not document.strip():
        raise ValueError("Văn bản quy chế đang trống.")
    template = prompt_path.read_text(encoding="utf-8")
    _, system_header, messages = template.partition("## system\n")
    system, user_header, user = messages.partition("## user\n")
    if not system_header or not user_header or not system.strip() or user.count("{content}") != 1:
        raise ValueError("Thiếu phần hướng dẫn hoặc chỗ điền văn bản trong prompt.")

    # Keep the entire regulation: the guardrail's default 20k truncation would
    # silently omit later articles. Clean and wrap through M3's public entry.
    cleaned = prepare_untrusted_text(document, max_chars=max(len(document), 1))
    wrapped = wrap_untrusted(cleaned)
    return system.strip(), user.strip().replace("{content}", wrapped, 1)


def draft_regulation(
    document: str, generate: Callable[[str, str], str], *, prompt_path: Path = PROMPT_PATH
) -> str:
    """Build the prompt, validate the model response, and return a review draft."""
    system, user = _prompt_messages(document, prompt_path)
    response = generate(system, user).strip()
    fenced = _YAML_FENCE.fullmatch(response)
    if fenced:
        response = fenced[1]

    regulation = parse_regulation_yaml(response)
    source = " ".join(unicodedata.normalize("NFC", document).split())
    for rule in regulation.rules:
        excerpt = " ".join(unicodedata.normalize("NFC", rule.source_text).split())
        if excerpt not in source:
            raise ValueError(f"Quy tắc {rule.code}: đoạn nguyên văn không có trong văn bản nguồn.")
    data = regulation.model_dump(mode="json")
    data["approved_by"] = None
    body = yaml.dump(
        data,
        Dumper=_DraftDumper,
        allow_unicode=True,
        sort_keys=False,
        width=sys.maxsize,
    )
    annotated = "\n".join(f"{line} # VERIFY" for line in body.splitlines())
    return f"# BẢN NHÁP ĐỂ M4 VÀ M5 ĐỐI CHIẾU\n{annotated}\n"


def _generate_live(system: str, user: str) -> str:
    """Call only M1's documented gateway, with public regulation text only."""
    generate = getattr(gateway, "generate_structured", None)
    if not callable(generate):
        raise LLMUnavailableError(
            "M1 chưa triển khai cổng Gemini. Dùng --fake-response để kiểm thử ngoại tuyến."
        )
    result = generate(
        purpose=LLMPurpose.REGULATION_DRAFT,
        prompt_version="regulation_draft/v2",
        system_instruction=system,
        user_content=user,
        schema=RegulationFile,
        temperature=0.1,
        cacheable=True,
        user_id=None,
    )
    if not isinstance(result.value, RegulationFile):
        raise LLMOutputInvalidError("Cổng Gemini trả về bản nháp sai định dạng quy chế.")
    return yaml.safe_dump(result.value.model_dump(mode="json"), allow_unicode=True, sort_keys=False)


def main() -> int:
    """Draft via the gateway, or explicitly select an offline saved response."""
    parser = argparse.ArgumentParser(
        description="Soạn YAML nháp của quy chế để M4 và M5 đối chiếu."
    )
    parser.add_argument("document", type=Path, help="Tệp văn bản quy chế")
    parser.add_argument("--fake-response", type=Path, help="Tệp phản hồi giả; bỏ qua cổng Gemini")
    parser.add_argument("--output", type=Path, help="Tệp YAML nháp cần tạo")
    args = parser.parse_args()

    def read_fake_response(_system: str, _user: str) -> str:
        return args.fake_response.read_text(encoding="utf-8-sig")

    try:
        document = args.document.read_text(encoding="utf-8-sig")
        if args.fake_response is not None:
            draft = draft_regulation(document, read_fake_response)
        else:
            draft = draft_regulation(document, _generate_live, prompt_path=STRUCTURED_PROMPT_PATH)
        if args.output is None:
            sys.stdout.write(draft)
        else:
            with args.output.open("x", encoding="utf-8") as output:
                output.write(draft)
    except AppError as error:
        print(f"Không tạo được bản nháp quy chế.\n{error.message_vi}", file=sys.stderr)
        return 1
    except (OSError, ValueError, yaml.YAMLError) as error:
        print(f"Không tạo được bản nháp quy chế.\n{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
