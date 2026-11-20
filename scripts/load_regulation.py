"""Validate, load and activate YAML with python -m scripts.load_regulation.

Owner: M4 | Layer: edge
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

import argparse
import sys
import warnings
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from yaml import YAMLError

from app.core.errors import AppError
from app.db import get_session_factory
from app.modules.drl.regulation import load_regulation_file
from app.modules.drl.regulation_loader import read_regulation_file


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
    args = parser.parse_args()
    try:
        with warnings.catch_warnings(record=True) as notices:
            warnings.simplefilter("always", UserWarning)
            if args.check:
                regulation = read_regulation_file(args.file)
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
