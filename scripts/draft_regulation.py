"""Prepare a regulation draft for review, with an offline response for testing.

Owner: M4 | Layer: edge
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

import argparse
import re
import sys
from collections.abc import Callable
from pathlib import Path

import yaml
from yaml.nodes import ScalarNode

from app.modules.drl.regulation_loader import parse_regulation_yaml

PROMPT_PATH = (
    Path(__file__).resolve().parents[1] / "prompts" / "regulation_draft" / "v1.md"
)
_YAML_FENCE = re.compile(
    r"```(?:yaml|yml)?[ \t]*\n(.*?)\n```", re.DOTALL | re.IGNORECASE
)


class _DraftDumper(yaml.SafeDumper):
    def represent_str(self, data: str) -> ScalarNode:
        """Quote multiline strings so review markers stay outside YAML values."""
        style = '"' if data.splitlines() != [data] else None
        return self.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_DraftDumper.add_representer(str, _DraftDumper.represent_str)


def _prompt_messages(document: str) -> tuple[str, str]:
    if not document.strip():
        raise ValueError("Văn bản quy chế đang trống.")
    template = PROMPT_PATH.read_text(encoding="utf-8")
    _, system_header, messages = template.partition("## system\n")
    system, user_header, user = messages.partition("## user\n")
    if (
        not system_header
        or not user_header
        or not system.strip()
        or user.count("{content}") != 1
    ):
        raise ValueError("Thiếu phần hướng dẫn hoặc chỗ điền văn bản trong prompt.")

    # This offline boundary uses the same delimiters as M3's guardrail contract.
    escaped = document.replace("</announcement>", "&lt;/announcement&gt;")
    wrapped = f"<announcement>\n{escaped}\n</announcement>"
    return system.strip(), user.strip().replace("{content}", wrapped, 1)


def draft_regulation(document: str, generate: Callable[[str, str], str]) -> str:
    """Build the prompt, validate the model response, and return a review draft."""
    system, user = _prompt_messages(document)
    response = generate(system, user).strip()
    fenced = _YAML_FENCE.fullmatch(response)
    if fenced:
        response = fenced[1]

    regulation = parse_regulation_yaml(response)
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


def main() -> int:
    """Read a synthetic response file in place of a live Gemini response."""
    parser = argparse.ArgumentParser(
        description="Soạn YAML nháp của quy chế bằng phản hồi mẫu."
    )
    parser.add_argument("document", type=Path, help="Tệp văn bản quy chế")
    parser.add_argument(
        "--fake-response", required=True, type=Path, help="Tệp phản hồi Gemini giả"
    )
    parser.add_argument("--output", type=Path, help="Tệp YAML nháp cần tạo")
    args = parser.parse_args()

    def read_fake_response(_system: str, _user: str) -> str:
        return args.fake_response.read_text(encoding="utf-8-sig")

    try:
        document = args.document.read_text(encoding="utf-8-sig")
        draft = draft_regulation(document, read_fake_response)
        if args.output is None:
            sys.stdout.write(draft)
        else:
            with args.output.open("x", encoding="utf-8") as output:
                output.write(draft)
    except (OSError, ValueError, yaml.YAMLError) as error:
        print(f"Không tạo được bản nháp quy chế.\n{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
