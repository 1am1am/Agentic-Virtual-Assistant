"""Check one YAML file with python -m scripts.load_regulation <file> --check.

Owner: M4 | Layer: edge
Module doc: docs/modules/M04_Regulation_and_Notifications.md
"""

import argparse
import sys
import warnings
from pathlib import Path

from pydantic import ValidationError
from yaml import YAMLError

from app.modules.drl.regulation_loader import read_regulation_file


def main() -> int:
    """Validate a regulation file without a database connection."""
    parser = argparse.ArgumentParser(description="Kiểm tra tệp YAML quy chế.")
    parser.add_argument("file", type=Path, help="Đường dẫn đến tệp YAML")
    parser.add_argument(
        "--check", action="store_true", required=True, help="Chỉ kiểm tra dữ liệu"
    )
    args = parser.parse_args()
    try:
        with warnings.catch_warnings(record=True) as notices:
            warnings.simplefilter("always", UserWarning)
            regulation = read_regulation_file(args.file)
    except (OSError, UnicodeError, YAMLError, ValidationError) as error:
        print(f"Tệp quy chế không hợp lệ: {args.file}\n{error}", file=sys.stderr)
        return 1

    for notice in notices:
        print(f"Cảnh báo: {notice.message}", file=sys.stderr)
    print(
        f"{regulation.code}: hợp lệ ({len(regulation.categories)} nhóm, {len(regulation.rules)} quy tắc)."
    )
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
