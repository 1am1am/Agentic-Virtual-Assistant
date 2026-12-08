"""Import posts written by the Facebook crawler on the same server (Plan 4B §3b).

Owner: M9 | Layer: edge | Status: implemented (Plan 4B)

Same checks and the same queue as `POST /internal/ingest/facebook`, without HTTP or a signature:
the files are already on the server. Nothing is sent to the LLM here; `process-ingest-queue`
processes the imported posts on its next run. Importing a post twice stores it once.

Two layouts of `DIR` are accepted:
- `DIR/posts.jsonl`: one `meta` JSON per line; the images of a post are `DIR/<post_id>/<part>.*`.
- The worker's `--dry-run` outbox: `DIR/<post_id>/meta.json` and `DIR/<post_id>/<part>.jpg`.

Usage:
    uv run python scripts/import_facebook.py workers/facebook_crawler/outbox
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from app.db import get_session_factory
from app.modules.ingestion import service as ingestion_service


def _image_file(post_dir: Path, part: str) -> Path | None:
    """The first file of `post_dir` named `<part>.<ext>` (the worker writes `.jpg`)."""
    matches = sorted(p for p in post_dir.glob(f"{part}.*") if p.is_file())
    return matches[0] if matches else None


def iter_posts(root: Path) -> Iterator[tuple[str, dict[str, Any] | None, list[bytes] | None]]:
    """Yield `(label, meta, images)`; `meta is None` marks an unreadable entry (label says why)."""
    jsonl = root / "posts.jsonl"
    if jsonl.is_file():
        lines = jsonl.read_text(encoding="utf-8").splitlines()
        metas = [(f"posts.jsonl:{n}", line) for n, line in enumerate(lines, 1) if line.strip()]
    else:
        metas = [
            (str(p.relative_to(root)), p.read_text(encoding="utf-8"))
            for p in sorted(root.glob("*/meta.json"))
        ]
    for label, text in metas:
        try:
            meta = json.loads(text)
        except json.JSONDecodeError:
            yield f"{label}: not valid JSON", None, None
            continue
        if not isinstance(meta, dict) or not isinstance(meta.get("post_id"), str):
            yield f"{label}: no post_id", None, None
            continue
        post_dir = root / meta["post_id"]
        images: list[bytes] = []
        missing: list[str] = []
        for ref in meta.get("images") or []:
            part = ref.get("part") if isinstance(ref, dict) else None
            found = _image_file(post_dir, part) if isinstance(part, str) else None
            if found is None:
                missing.append(str(part))
            else:
                images.append(found.read_bytes())
        if missing:
            yield f"{label}: missing image files {', '.join(missing)}", None, None
            continue
        yield label, meta, images


def import_dir(root: Path) -> dict[str, int]:
    """Import every post of `root`; returns counts `queued`, `duplicate`, `rejected`."""
    counts = {"queued": 0, "duplicate": 0, "rejected": 0}
    factory = get_session_factory()
    for label, meta, images in iter_posts(root):
        if meta is None or images is None:
            print(f"rejected {label}")
            counts["rejected"] += 1
            continue
        try:
            with factory() as db:
                raw_id, created = ingestion_service.import_facebook_post(db, meta, images)
        except ingestion_service.IngestRejectedError as exc:
            print(f"rejected {label}: {exc.reason}")
            counts["rejected"] += 1
            continue
        counts["queued" if created else "duplicate"] += 1
        print(f"{'queued' if created else 'duplicate'} {label} -> {raw_id}")
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import crawled Facebook posts into the queue.")
    parser.add_argument("directory", type=Path, help="posts.jsonl folder or the worker's outbox")
    args = parser.parse_args(argv)
    if not args.directory.is_dir():
        print(f"not a directory: {args.directory}", file=sys.stderr)
        return 2
    counts = import_dir(args.directory)
    print(
        f"queued {counts['queued']}, duplicate {counts['duplicate']}, rejected {counts['rejected']}"
    )
    return 1 if counts["rejected"] else 0


if __name__ == "__main__":
    sys.exit(main())
