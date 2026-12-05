"""Cau hinh crawler: doc bien moi truong truoc, roi toi workers/facebook_crawler/.env.

Owner: nguoi lam crawler (M3) | Chay ngoai app CampusQuest (Planning 05, Plan 4B muc 1)
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENV_FILE = ROOT / ".env"


def read_env_file(path: Path) -> dict[str, str]:
    """Doc cac dong KEY=VALUE; bo dong trong, dong ghi chu va dau nhay bao quanh gia tri.

    >>> import tempfile
    >>> p = Path(tempfile.mkdtemp()) / ".env"
    >>> _ = p.write_text('# x\\nA=1\\nB = "hai"\\nbad line\\n')
    >>> read_env_file(p)
    {'A': '1', 'B': 'hai'}
    """
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        values[name.strip()] = value.strip().strip("\"'")
    return values


@dataclass(frozen=True)
class IngestConfig:
    url: str
    secret: str


def load_ingest_config(env_file: Path = ENV_FILE) -> IngestConfig:
    """INGEST_WEBHOOK_URL va INGEST_WEBHOOK_SECRET; bien moi truong thang .env."""
    file_values = read_env_file(env_file)

    def get(name: str) -> str:
        return os.environ.get(name) or file_values.get(name, "")

    return IngestConfig(url=get("INGEST_WEBHOOK_URL"), secret=get("INGEST_WEBHOOK_SECRET"))
