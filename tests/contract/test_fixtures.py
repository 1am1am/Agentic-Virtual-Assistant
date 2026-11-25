"""Every contract fixture validates against its DTO (IO-12, IO-59; docs/handoff/Module_IO_Rules.md §17).

Owner: M3 | Layer: test
Layout: tests/fixtures/contracts/<DTOName>/<case>.json, written with model_dump(mode="json").
Loading goes through M1's `load_fixture` (app/core/stubs.py), the same path stubs use.
"""

import importlib
import inspect
import pkgutil
from pathlib import Path

import pytest
from pydantic import BaseModel

import app.contracts as contracts
from app.core.stubs import load_fixture

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "contracts"


def contract_models() -> dict[str, type[BaseModel]]:
    """Every Pydantic model defined in app/contracts/*, by class name (names are unique)."""
    models: dict[str, type[BaseModel]] = {}
    for info in pkgutil.iter_modules(contracts.__path__):
        module = importlib.import_module(f"app.contracts.{info.name}")
        for name, obj in vars(module).items():
            if (
                inspect.isclass(obj)
                and issubclass(obj, BaseModel)
                and obj.__module__ == module.__name__
            ):
                assert name not in models or models[name] is obj, (
                    f"two contract models named {name}"
                )
                models[name] = obj
    return models


MODELS = contract_models()
CASES = sorted(FIXTURES.glob("*/*.json"))


def test_contract_models_are_found() -> None:
    assert {"CurrentUser", "ActivityDTO", "NormalizedActivity"} <= set(MODELS)


def test_every_fixture_folder_names_a_contract_model() -> None:
    folders = sorted(p.name for p in FIXTURES.iterdir() if p.is_dir())
    unknown = [name for name in folders if name not in MODELS]
    assert unknown == [], f"fixture folders that are not contract DTOs: {unknown}"


def test_no_stray_files_outside_model_folders() -> None:
    stray = sorted(p.name for p in FIXTURES.iterdir() if p.is_file() and p.name != ".gitkeep")
    assert stray == [], f"put fixtures in tests/fixtures/contracts/<DTOName>/: {stray}"


@pytest.mark.parametrize("path", CASES, ids=[f"{p.parent.name}/{p.stem}" for p in CASES])
def test_fixture_validates_against_its_dto(path: Path) -> None:
    model = MODELS[path.parent.name]
    assert isinstance(load_fixture(model, path.stem), model)
