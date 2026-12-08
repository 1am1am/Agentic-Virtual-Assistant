"""Every LLM prompt built from untrusted content goes through wrap_untrusted (M03 §11, AGENTS.md §4.5).

Owner: M3 | Layer: test
Acceptance criterion of docs/modules/M03_AI_Quality_and_Safety.md §11: "Every untrusted-content
prompt uses `wrap_untrusted` (code search)". AST scan of app/ (standard library only).

A call site passes `user_content=` (structured/text generation) or `state=` to Jev.
Its provider input must
come from `wrap_untrusted(...)`: directly, through local variables of the same function, or
through a function that calls it (same module, or `module.function` of an imported app module).
Comments and docstrings are not code, so a commented-out call (P1 timetable) is not a call site.
"""

import ast
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
APP = REPO_ROOT / "app"
WRAP = "wrap_untrusted"
MAX_DEPTH = 4

# Known violations, each with its owner and why. Strict xfail: fixing one makes CI say so.
KNOWN_UNWRAPPED = {
    # Owner M9, needs M3's approval (CR docs/notes/cr-plan-4b-facebook-ingest.md): the provider input
    # is binary post images (`Part`), which a text delimiter cannot wrap. The system instruction marks
    # the image text as untrusted; the answer is Pydantic-validated and `prepare_untrusted_text`-ed.
    "app/modules/ingestion/poster_images.py": "Plan 4B: binary image parts cannot be text-wrapped",
}


@dataclass(frozen=True)
class CallSite:
    path: Path
    line: int
    function: ast.FunctionDef | ast.AsyncFunctionDef | None
    user_content: ast.expr

    @property
    def name(self) -> str:
        return f"{self.path.relative_to(self.root).as_posix()}:{self.line}"

    @property
    def root(self) -> Path:
        return REPO_ROOT if self.path.is_relative_to(REPO_ROOT) else self.path.parents[-2]


def _calls_wrap(node: ast.AST) -> bool:
    return any(
        isinstance(n, ast.Call)
        and (
            (isinstance(n.func, ast.Name) and n.func.id == WRAP)
            or (isinstance(n.func, ast.Attribute) and n.func.attr == WRAP)
        )
        for n in ast.walk(node)
    )


def _functions(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    return {
        n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _imported_modules(tree: ast.Module) -> dict[str, str]:
    """Local alias -> dotted module, for `from app.x import mod` and `import app.x.mod as m`."""
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("app"):
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("app."):
                    aliases[alias.asname or alias.name.split(".")[-1]] = alias.name
    return aliases


class Resolver:
    """Follows a `user_content` expression back to a `wrap_untrusted` call."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._trees: dict[Path, ast.Module] = {}

    def tree(self, path: Path) -> ast.Module:
        if path not in self._trees:
            self._trees[path] = ast.parse(path.read_text(encoding="utf-8"))
        return self._trees[path]

    def _module_path(self, dotted: str) -> Path | None:
        path = self.root / Path(*dotted.split("."))
        file = path.with_suffix(".py")
        return file if file.is_file() else None

    def _function_wraps(self, func: ast.AST, path: Path, depth: int) -> bool:
        """A function wraps when it calls wrap_untrusted, or returns something that does."""
        if _calls_wrap(func):
            return True
        returns = [n.value for n in ast.walk(func) if isinstance(n, ast.Return) and n.value]
        return any(self.wraps(value, func, path, depth + 1) for value in returns)

    def wraps(self, expr: ast.AST, scope: ast.AST | None, path: Path, depth: int = 0) -> bool:
        if depth > MAX_DEPTH:
            return False
        if _calls_wrap(expr):
            return True
        tree = self.tree(path)
        functions = _functions(tree)
        modules = _imported_modules(tree)
        for node in ast.walk(expr):
            if isinstance(node, ast.Name) and scope is not None:
                for assign in ast.walk(scope):
                    if (
                        isinstance(assign, ast.Assign)
                        and any(isinstance(t, ast.Name) and t.id == node.id for t in assign.targets)
                        and self.wraps(assign.value, scope, path, depth + 1)
                    ):
                        return True
            if isinstance(node, ast.Call):
                func = node.func
                if (
                    isinstance(func, ast.Name)
                    and func.id in functions
                    and self._function_wraps(functions[func.id], path, depth)
                ):
                    return True
                if (
                    isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id in modules
                ):
                    other = self._module_path(modules[func.value.id])
                    if other is not None:
                        target = _functions(self.tree(other)).get(func.attr)
                        if target is not None and self._function_wraps(target, other, depth):
                            return True
        return False


def call_sites(files: list[Path], resolver: Resolver) -> list[CallSite]:
    sites = []
    for path in files:
        tree = resolver.tree(path)
        parents: dict[ast.AST, ast.AST] = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            jev_request = isinstance(node.func, ast.Attribute) and node.func.attr == "evaluate_jev"
            input_argument = "state" if jev_request else "user_content"
            content = next((k.value for k in node.keywords if k.arg == input_argument), None)
            if content is None:
                continue
            scope = node
            while scope in parents and not isinstance(
                scope, (ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                scope = parents[scope]
            function = scope if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)) else None
            sites.append(CallSite(path, node.lineno, function, content))
    return sites


def unwrapped(site: CallSite, resolver: Resolver) -> bool:
    return not resolver.wraps(site.user_content, site.function, site.path)


def _app_files() -> list[Path]:
    llm_internals = APP / "llm"  # the gateway itself forwards user_content; it builds no prompt
    return sorted(
        p
        for p in APP.rglob("*.py")
        if "__pycache__" not in p.parts and not p.is_relative_to(llm_internals)
    )


RESOLVER = Resolver(REPO_ROOT)
SITES = call_sites(_app_files(), RESOLVER)


def _params() -> list[object]:
    params = []
    for site in SITES:
        key = site.path.relative_to(REPO_ROOT).as_posix()
        reason = KNOWN_UNWRAPPED.get(key)
        marks = [pytest.mark.xfail(reason=reason, strict=True)] if reason else []
        params.append(pytest.param(site, id=site.name, marks=marks))
    return params


def test_the_scan_finds_the_known_llm_call_sites() -> None:
    """An empty scan would pass silently: extraction and the ĐRL tagger must be found."""
    found = {site.path.relative_to(REPO_ROOT).as_posix() for site in SITES}
    assert {
        "app/modules/extraction/service.py",
        "app/modules/extraction/jev.py",
        "app/modules/extraction/jev_assist.py",
        "app/modules/drl/tagger.py",
    } <= found


@pytest.mark.parametrize("site", _params())
def test_user_content_goes_through_wrap_untrusted(site: CallSite) -> None:
    assert not unwrapped(site, RESOLVER), (
        f"{site.name}: provider input does not come from wrap_untrusted(); untrusted announcement "
        "or user text must be wrapped (AGENTS.md §4.5, app/modules/quality/guardrails.py)"
    )


def test_known_violations_still_exist() -> None:
    """Remove an entry of KNOWN_UNWRAPPED when its file no longer calls the LLM."""
    files = {site.path.relative_to(REPO_ROOT).as_posix() for site in SITES}
    assert set(KNOWN_UNWRAPPED) <= files


# --- the check tests itself on toy packages ---------------------------------------------------

TOY = {
    "helpers.py": (
        "from app.modules.quality.guardrails import wrap_untrusted\n"
        "def build(text):\n"
        "    return 'Data:\\n' + wrap_untrusted(text)\n"
    ),
    "good_direct.py": ("def run(gen, text):\n    return gen(user_content=wrap_untrusted(text))\n"),
    "good_local.py": (
        "def payload(text):\n"
        "    return wrap_untrusted(text)\n"
        "def run(gen, text):\n"
        "    body = payload(text)\n"
        "    content = 'Header\\n' + body\n"
        "    return gen(purpose='x', user_content=content)\n"
    ),
    "good_module.py": (
        "from app.toy import helpers\n"
        "def run(gen, text):\n"
        "    prepared = helpers.build(text)\n"
        "    return gen(user_content=prepared)\n"
    ),
    "bad_json.py": (
        "import json\n"
        "def run(gen, changes):\n"
        "    content = json.dumps(changes)\n"
        "    return gen(user_content=content)\n"
    ),
    "bad_comment.py": (
        "def run(gen, text):\n"
        "    # gen(user_content=wrap_untrusted(text))  -- a comment is not a wrap\n"
        "    return gen(user_content=text)\n"
    ),
}


def test_the_check_tells_wrapped_from_unwrapped(tmp_path: Path) -> None:
    package = tmp_path / "app" / "toy"
    package.mkdir(parents=True)
    for name, code in TOY.items():
        (package / name).write_text(code, encoding="utf-8")
    resolver = Resolver(tmp_path)
    sites = call_sites(sorted(package.glob("*.py")), resolver)
    verdict = {site.path.name: unwrapped(site, resolver) for site in sites}
    assert verdict == {
        "bad_comment.py": True,
        "bad_json.py": True,
        "good_direct.py": False,
        "good_local.py": False,
        "good_module.py": False,
    }
