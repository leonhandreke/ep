"""Import order: the server and the worker start whatever the tests import first.

The test session imports modules in its own order (``tests/conftest.py``), which can
hide an import cycle that breaks ``uvicorn ep.main:app``: each entry point is imported
in a fresh interpreter. And the ``ep`` package has no import cycles at all, counting
imports under ``TYPE_CHECKING`` and inside functions (they only hide one).
"""

import ast
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

import ep

ROOT = Path(ep.__file__).parent
ENTRY_POINTS = [
    "ep.main",  # uvicorn ep.main:app
    "ep.jobs.worker",  # the worker (also run in ep.main's process)
    "ep.jobs.tasks",
    "ep.subsonic",
    "ep.api.reads.radio",
    "ep.match_review",
    "ep.importers.albums",
    "ep.importers.framework",
]
# Cycles of annotations only, allowed: (module, module it imports under TYPE_CHECKING).
ALLOWED = {("ep.repositories", "ep.settings")}


@pytest.mark.parametrize("module", ENTRY_POINTS)
def test_entry_point_imports_on_its_own(module: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", f"import {module}"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def _modules() -> dict[str, Path]:
    modules = {}
    for path in ROOT.rglob("*.py"):
        parts = ["ep", *path.relative_to(ROOT).with_suffix("").parts]
        if parts[-1] == "__init__":
            parts.pop()
        modules[".".join(parts)] = path
    return modules


def _imported(module: str, path: Path, modules: dict[str, Path]) -> Iterator[str]:
    """The ``ep`` modules ``module`` imports, anywhere in it, and the packages whose
    ``__init__`` that runs (not its own: a package's modules import each other)."""
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    for node in ast.walk(ast.parse(path.read_text(), str(path))):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = package.rsplit(".", node.level - 1)[0] if node.level > 1 else package
                base = f"{anchor}.{base}" if base else anchor
            # "from ep.x import y": the module ep.x.y if there is one, else ep.x.
            names = [
                f"{base}.{a.name}" if f"{base}.{a.name}" in modules else base for a in node.names
            ]
        for name in names:
            while name and name not in modules:
                name = name.rpartition(".")[0]
            # The module and the packages it is in, without those ``module`` is in.
            while name.startswith("ep") and not (module + ".").startswith(name + "."):
                if name != module:
                    yield name
                name = name.rpartition(".")[0]


def _cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """The strongly connected components of more than one module (Tarjan)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    found: list[list[str]] = []

    def visit(node: str) -> None:
        index[node] = low[node] = len(index)
        stack.append(node)
        on_stack.add(node)
        for other in graph[node]:
            if other not in index:
                visit(other)
                low[node] = min(low[node], low[other])
            elif other in on_stack:
                low[node] = min(low[node], index[other])
        if low[node] == index[node]:
            component = []
            while True:
                other = stack.pop()
                on_stack.discard(other)
                component.append(other)
                if other == node:
                    break
            if len(component) > 1:
                found.append(sorted(component))

    sys.setrecursionlimit(max(sys.getrecursionlimit(), 10_000))
    for node in sorted(graph):
        if node not in index:
            visit(node)
    return found


def test_no_import_cycles() -> None:
    modules = _modules()
    graph = {m: set(_imported(m, path, modules)) - {m} for m, path in modules.items()}
    for module, other in ALLOWED:
        graph[module].discard(other)
    assert _cycles(graph) == []
