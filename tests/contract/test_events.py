"""Event subscribers match docs/handoff/Module_IO_Rules.md §7.2 (IO-51, IO-52; §17).

Owner: M3 | Layer: test
- Every DomainEvent in app/contracts/events.py has the documented subscribers, and no other.
- An implemented `handlers.py` defines `register()`, which subscribes exactly its §7.2 events, and
  `app/main.py` imports it (IO-51: main.py calls every register()).
- A `handlers.py` that is still a skeleton is skipped with a reason, so the check turns on by
  itself when the owner implements it.
Dispatch behaviour (after commit, a failing handler never reaches the publisher) is tested by M1
in tests/unit/core/test_events.py and is not repeated here.
"""

import ast
import importlib
import inspect
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest

from app.config import Settings
from app.contracts import events as contract_events
from app.contracts.events import (
    ActivityCancelled,
    ActivityChanged,
    ActivityMerged,
    ActivityPublished,
    DomainEvent,
    RegulationActivated,
    UserContextChanged,
)
from app.core import events

REPO_ROOT = Path(__file__).resolve().parents[2]

# §7.2: event → packages whose handlers.py subscribes to it.
SUBSCRIBERS: dict[type[DomainEvent], frozenset[str]] = {
    ActivityPublished: frozenset({"drl", "discord"}),
    ActivityChanged: frozenset({"drl", "tracker", "discord"}),
    ActivityCancelled: frozenset({"tracker", "discord"}),
    ActivityMerged: frozenset({"tracker", "recommendation", "verification", "discord"}),
    RegulationActivated: frozenset({"drl"}),
    UserContextChanged: frozenset({"recommendation"}),
}
PACKAGES = sorted({package for packages in SUBSCRIBERS.values() for package in packages})


def expected_events(package: str) -> set[type[DomainEvent]]:
    return {event for event, packages in SUBSCRIBERS.items() if package in packages}


def handlers_path(package: str) -> Path:
    return REPO_ROOT / "app" / "modules" / package / "handlers.py"


def is_skeleton(path: Path) -> bool:
    return "Status: skeleton" in path.read_text(encoding="utf-8")[:600]


@pytest.fixture
def isolated_subscribers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run with an empty subscriber table; restore the real one afterwards."""
    monkeypatch.setattr(events, "_subscribers", {})
    monkeypatch.setattr(events, "_transactional_subscribers", {})


def subscriptions_of(register: Callable[[], None], module_name: str) -> set[type[DomainEvent]]:
    """Events that `register()` subscribes a handler of `module_name` to (call it isolated)."""
    register()
    return {
        event
        for registry in (events._subscribers, events._transactional_subscribers)
        for event, handlers in registry.items()
        if any(getattr(h, "__module__", None) == module_name for h in handlers)
    }


def test_every_contract_event_has_documented_subscribers() -> None:
    declared = {
        obj
        for obj in vars(contract_events).values()
        if inspect.isclass(obj) and issubclass(obj, DomainEvent) and obj is not DomainEvent
    }
    assert declared == set(SUBSCRIBERS), (
        "new or removed event: update §7.2 by contract change (IO-52)"
    )


def test_only_documented_packages_have_handlers() -> None:
    found = sorted(p.parent.name for p in (REPO_ROOT / "app" / "modules").glob("*/handlers.py"))
    assert found == PACKAGES


@pytest.mark.parametrize("package", PACKAGES)
def test_handlers_subscribe_exactly_their_events(
    package: str, isolated_subscribers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = handlers_path(package)
    if is_skeleton(path):
        pytest.skip(f"app/modules/{package}/handlers.py is a skeleton (checked once implemented)")
    module = importlib.import_module(f"app.modules.{package}.handlers")
    register = getattr(module, "register", None)
    assert callable(register), f"{package}/handlers.py must define register() (IO-51)"
    if package == "discord":
        settings = Settings(_env_file=None)
        assert subscriptions_of(partial(register, settings), module.__name__) == set()
        monkeypatch.setattr(module, "feed_ready", lambda _: True)
        register = partial(register, settings)
    assert subscriptions_of(register, module.__name__) == expected_events(package)
    if package == "discord":
        assert not events._subscribers
        assert set(events._transactional_subscribers) == expected_events(package)


@pytest.mark.parametrize("package", PACKAGES)
def test_main_registers_implemented_handlers(package: str) -> None:
    if is_skeleton(handlers_path(package)):
        pytest.skip(f"app/modules/{package}/handlers.py is a skeleton (checked once implemented)")
    tree = ast.parse((REPO_ROOT / "app" / "main.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported |= {f"{node.module}.{alias.name}" for alias in node.names} | {node.module}
        elif isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
    assert f"app.modules.{package}.handlers" in imported, (
        f"app/main.py must import and register app.modules.{package}.handlers (IO-51)"
    )


# --- the helper itself ---------------------------------------------------------------------


def _fake_handler(event: DomainEvent) -> None:
    """A handler defined in this test module."""


def test_subscriptions_are_read_per_module(isolated_subscribers: None) -> None:
    def register() -> None:
        events.subscribe(ActivityPublished, _fake_handler)
        events.subscribe(ActivityChanged, _fake_handler)

    assert subscriptions_of(register, __name__) == {ActivityPublished, ActivityChanged}
    assert subscriptions_of(lambda: None, "app.modules.drl.handlers") == set()
    assert {ActivityPublished, ActivityChanged} != expected_events("drl")  # a missing event shows
