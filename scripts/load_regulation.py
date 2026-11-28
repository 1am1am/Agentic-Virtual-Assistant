"""Validate, load and activate YAML with python -m scripts.load_regulation.

Owner: M4 | Layer: edge
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

import argparse
import hashlib
import sys
import warnings
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from yaml import YAMLError

from app.core.errors import AppError
from app.db import get_session_factory
from app.modules.drl.regulation import load_regulation_file
from app.modules.drl.regulation_loader import RegulationFile, _read_regulation


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _review_markdown(regulation: RegulationFile, digest: str) -> str:
    """Generate an unsigned checklist bound to exact YAML bytes; never assert approval."""
    lines = [
        f"# T4.5 · Phiếu đối chiếu {regulation.code}",
        "",
        "Trạng thái: **chờ M4 và M5 đối chiếu từng dòng**. Phiếu được sinh từ YAML; "
        "tính hợp lệ của dữ liệu không chứng minh văn bản đang áp dụng hay số điểm đã đúng.",
        "",
        f"- SHA-256 YAML: `{digest}`",
        f"- Căn cứ ghi trong YAML: {_cell(regulation.document_reference)}",
        f"- Kỳ tính điểm: `{regulation.term_scope}`.",
        f"- Hiệu lực ghi trong YAML: `{regulation.effective_from}`; "
        f"kết thúc: `{regulation.effective_to or 'chưa ghi'}`.",
        "- M4 và M5 điền kết quả rà soát và ký trên phiếu này.",
        "",
        "Mỗi người rà độc lập tên nhóm, trần, nguồn áp dụng đúng học kỳ; với mỗi luật, "
        "mở YAML kiểm tra nguyên văn, điều kiện, mức điểm và giới hạn với tài liệu gốc. "
        "Nếu kết hợp nhiều văn bản, cần xác nhận căn cứ cho phép áp dụng cùng nhau.",
        "",
        "| Nhóm | Tên ghi trong YAML | Trần | M4 | M5 |",
        "|---|---|---:|---|---|",
    ]
    for item in regulation.categories:
        lines.append(f"| {item.code} | {_cell(item.name)} | {item.max_points:g} | [ ] | [ ] |")
    lines += [
        "",
        f"## {len(regulation.rules)} luật cần đối chiếu",
        "",
        "| Mã luật | Nhóm | Nội dung | Điểm min–max | Trần/kỳ | Căn cứ | M4 | M5 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for rule in regulation.rules:
        minimum = "null" if rule.points_min is None else f"{rule.points_min:g}"
        maximum = "null" if rule.points_max is None else f"{rule.points_max:g}"
        cap = "null" if rule.per_term_cap is None else f"{rule.per_term_cap:g}"
        lines.append(
            f"| {rule.code} | {rule.category} | {_cell(rule.description)} | "
            f"{minimum}–{maximum} | {cap} | {_cell(rule.citation)} | [ ] | [ ] |"
        )
    lines += [
        "",
        "- [ ] M4 và M5 xác nhận văn bản áp dụng, học kỳ, chương trình và toàn bộ luật ở trên.",
        "- [ ] Đối chiếu từng `source_text` với bản gốc; kiểm tra điều kiện, điểm và giới hạn.",
        "- [ ] Nếu sửa YAML, tạo lại phiếu theo SHA mới và rà lại phần thay đổi.",
        "- [ ] Bỏ hết `# VERIFY` sau khi con người đã kiểm tra; ghi tên và ngày đồng duyệt.",
        "- [ ] Chạy test tích hợp PostgreSQL, sau đó người phụ trách mới dùng `--activate --approved-by`.",
        "",
        "Chữ ký M4: ____________________   Ngày: ____________________",
        "",
        "Chữ ký M5: ____________________   Ngày: ____________________",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    """Check without DB access, or explicitly store/activate in one transaction."""
    parser = argparse.ArgumentParser(description="Kiểm tra, nạp và kích hoạt tệp YAML quy chế.")
    parser.add_argument("file", type=Path, help="Đường dẫn đến tệp YAML")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--check", action="store_true", help="Chỉ kiểm tra, không kết nối cơ sở dữ liệu"
    )
    mode.add_argument(
        "--activate", action="store_true", help="Nạp và kích hoạt sau khi đã đồng duyệt"
    )
    mode.add_argument("--load", action="store_true", help="Nạp nhưng chưa kích hoạt")
    parser.add_argument("--approved-by", default="", help="Người thực hiện đồng duyệt (M4 và M5)")
    parser.add_argument(
        "--review-output", type=Path, help="Tạo phiếu đối chiếu mới, chỉ dùng cùng --check"
    )
    args = parser.parse_args()
    if args.review_output is not None and not args.check:
        parser.error("--review-output phải dùng cùng --check")
    try:
        with warnings.catch_warnings(record=True) as notices:
            warnings.simplefilter("always", UserWarning)
            if args.check:
                content, regulation = _read_regulation(args.file)
                if args.review_output is not None:
                    digest = hashlib.sha256(content).hexdigest()
                    with args.review_output.open("x", encoding="utf-8") as output:
                        output.write(_review_markdown(regulation, digest))
            else:
                with get_session_factory()() as db:
                    version_id = load_regulation_file(
                        db, args.file, activate=args.activate, approved_by=args.approved_by
                    )
    except AppError as error:
        print(error.message_vi, file=sys.stderr)
        return 1
    except SQLAlchemyError as error:
        print(
            f"Không nạp được quy chế vào cơ sở dữ liệu ({type(error).__name__}). "
            "Kiểm tra PostgreSQL và migration của M1.",
            file=sys.stderr,
        )
        return 1
    except (OSError, UnicodeError, YAMLError, ValidationError) as error:
        print(f"Tệp quy chế không hợp lệ: {args.file}\n{error}", file=sys.stderr)
        return 1

    for notice in notices:
        print(f"Cảnh báo: {notice.message}", file=sys.stderr)
    if args.check:
        print(
            f"{regulation.code}: hợp lệ ({len(regulation.categories)} nhóm, {len(regulation.rules)} quy tắc)."
        )
    else:
        state_vi = "đã kích hoạt" if args.activate else "đã nạp bản nháp"
        print(f"Quy chế {state_vi} ({version_id}).")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
