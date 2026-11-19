"""load_fixture(model, name): stubs return contract-valid data from tests/fixtures/contracts/<Model>/<n>.json.

Owner: M1 | Layer: L0 | Status: implemented (T1.4)
Shared platform code (owner M1). Any module may import it.
Contract: docs/handoff/Module_IO_Rules.md §13
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md

Until a service function is implemented its body is ``return load_fixture(<ReturnDTO>, "<case>")``
(IO-58). Fixtures are synthetic JSON written with ``model_dump(mode="json")`` (IO-59, IO-60). The
folder ``tests/fixtures/contracts/`` is resolved from this file's location, so it must be present
wherever the app runs (the Docker image must copy it while stubs exist).
"""

import re
from pathlib import Path

from pydantic import BaseModel

_FIXTURE_ROOT = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "contracts"
_NAME_PATTERN = re.compile(r"[A-Za-z0-9_-]+")


def load_fixture[T: BaseModel](model: type[T], name: str) -> T:
    """Load and validate ``tests/fixtures/contracts/<model.__name__>/<name>.json`` as ``model``.

    Raises ``ValueError`` if ``name`` is not a plain case name (letters, digits, ``_``, ``-``),
    ``FileNotFoundError`` (listing the available cases) if the file does not exist, and pydantic's
    ``ValidationError`` if the JSON does not match the DTO. These are developer errors, not
    user-facing ``AppError``s.

    >>> from app.contracts.common import CurrentUser
    >>> load_fixture(CurrentUser, "default").email
    'student@example.com'
    """
    if not _NAME_PATTERN.fullmatch(name):
        raise ValueError(f"Invalid fixture name {name!r}: use letters, digits, '_' and '-' only")
    folder = _FIXTURE_ROOT / model.__name__
    path = folder / f"{name}.json"
    if not path.is_file():
        available = sorted(p.stem for p in folder.glob("*.json")) if folder.is_dir() else []
        raise FileNotFoundError(
            f"No fixture {name!r} for {model.__name__}: expected "
            f"tests/fixtures/contracts/{model.__name__}/{name}.json (available: {available})"
        )
    return model.model_validate_json(path.read_text(encoding="utf-8"))
