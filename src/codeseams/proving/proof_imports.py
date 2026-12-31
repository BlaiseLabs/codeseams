"""Check that every name importable from a moved definition's old module still resolves to the same object."""

from __future__ import annotations

import ast
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from codeseams.moves.move_paths import canonical_name, path_parts
from codeseams.moves.move_python import Move
from codeseams.proving.proof_commands import run_command

# Runs in a separate Python, because importing a module runs its code. Prints go to stderr so the
# result on stdout stays clean JSON.
_PROBE = r"""
import importlib, json, sys
request = json.load(sys.stdin)
sys.path[:0] = request["paths"]
out, sys.stdout = sys.stdout, sys.stderr

def find(module, name):
    try:
        loaded = importlib.import_module(module)
    except ModuleNotFoundError as error:
        return None, ("missing", f"importing {module} raised ModuleNotFoundError: {error}", error.name or "")
    except BaseException as error:
        return None, ("module", f"importing {module} raised {type(error).__name__}: {error}")
    try:
        return getattr(loaded, name), None
    except BaseException as error:
        return None, ("name", f"{module}.{name} raised {type(error).__name__}: {error}")

results = []
for item in request["items"]:
    old, problem = find(item["old"], item["name"])
    if problem is None and item.get("new"):
        new, problem = find(item["new"], item["name"])
        if problem is None and new is not old:
            problem = ("different", f"{item['old']}.{item['name']} and {item['new']}.{item['name']} are different objects")
    results.append(problem)
out.write(json.dumps(results))
"""


@dataclass
class ImportSnapshot:
    """The names that imported from each old module before the move, and why the others would not.

    *broken* holds failures of the check itself. *reasons* says why the *unchecked* names would not import before
    the move, such as a package that is not installed or a module meant for another system.
    """

    names: list[tuple[str, str, str]] = field(default_factory=list)
    broken: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    unchecked: int = 0


def checked_names(work: Path, moves: list[Move]) -> list[tuple[str, str, str]]:
    """Return (old file, name, new file or empty) for each name to check, sorted.

    The names are the moved ones, every public name the old file defines at module level, and its __all__.
    A name that stays has no new file.
    """
    moved = {(source, name): plan_move.target for plan_move in moves for source, names in plan_move.sources
             for name in names}
    found = set()
    for source in sorted({source for source, _ in moved}):
        public = _public_names(work / source)
        found.update((source, name, moved.get((source, name), "")) for name in public)
    found.update((source, name, target) for (source, name), target in moved.items())
    return sorted(found)


def _public_names(path: Path) -> set[str]:
    """Return the names a file defines at module level that do not start with an underscore, plus __all__."""
    try:
        tree = ast.parse(path.read_bytes(), filename=str(path))
    except (OSError, SyntaxError, ValueError):
        return set()
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(target.id for target in targets if isinstance(target, ast.Name))
            names.update(_all_names(node))
    return {name for name in names if not name.startswith("_")}


def _all_names(node: ast.Assign | ast.AnnAssign) -> list[str]:
    """Return the strings listed in an __all__ assignment."""
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    if not any(isinstance(target, ast.Name) and target.id == "__all__" for target in targets):
        return []
    if not isinstance(node.value, (ast.List, ast.Tuple)):
        return []
    return [item.value for item in node.value.elts if isinstance(item, ast.Constant) and isinstance(item.value, str)]


def import_snapshot(work: Path, moves: list[Move], python: str, timeout: float) -> ImportSnapshot:
    """Find which names import from their old module before the move.

    Only a name importable before the move can be compared after it. The others are counted with the reason.
    """
    names = checked_names(work, moves)
    snapshot = ImportSnapshot()
    if not names:
        return snapshot
    problems = probe(work, [(source, name, "") for source, name, _ in names], python, timeout)
    local = _local_packages(work, [source for source, _, _ in names])
    for item, problem in zip(names, problems):
        if problem is None:
            snapshot.names.append(item)
        elif problem[0] == "crash":
            _add(snapshot.broken, problem[1])
        elif problem[0] != "name":
            snapshot.unchecked += 1
            _add(snapshot.reasons, _reason(problem, local))
    return snapshot


def _add(found: list[str], text: str) -> None:
    """Add one line to a list unless it is there already."""
    if text not in found:
        found.append(text)


def _reason(problem: tuple[str, ...], local: set[str]) -> str:
    """Say in a few words why a module would not import: a package not installed, or the error it raised."""
    if problem[0] == "missing" and _third_party(problem[2], local):
        return f"{problem[2].split('.')[0]} is not installed"
    return problem[1]


def _local_packages(work: Path, files: list[str]) -> set[str]:
    """Return the top-level names the project's own files import as, so a missing one is never third-party."""
    return {canonical_name(work, path).split(".")[0] for path in files}


def _third_party(missing: str, local: set[str]) -> bool:
    """Say whether a module that is not installed lies outside the project, such as a dependency."""
    return bool(missing) and missing.split(".")[0] not in local


def compare_imports(work: Path, snapshot: ImportSnapshot, python: str, timeout: float) -> list[str]:
    """Return one line for each name that no longer resolves to one object from its old and new module."""
    if not snapshot.names:
        return []
    problems = probe(work, snapshot.names, python, timeout)
    return [problem[1] for problem in problems if problem is not None]


def probe(work: Path, items: list[tuple[str, str, str]], python: str, timeout: float) -> list[tuple[str, ...] | None]:
    """Import each (old file, name, new file) in one fresh Python and return the problem with each, if any."""
    files = sorted({path for source, _, target in items for path in (source, target) if path})
    request = {"paths": sorted({str(work / _import_root(work, path)) for path in files}),
               "items": [{"old": canonical_name(work, source), "name": name,
                          "new": canonical_name(work, target) if target else ""} for source, name, target in items]}
    environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    ran = run_command([python, "-c", _PROBE], work, timeout, json.dumps(request).encode("utf-8"), environment)
    if not ran.passed:
        said = ran.stderr.decode("utf-8", errors="replace").strip().splitlines()
        reason = ran.problem or (f"{ran.outcome()}. {said[-1]}" if said else ran.outcome())
        return [("crash", f"the import check with {python} {reason}")] * len(items)
    return [tuple(problem) if problem else None for problem in json.loads(ran.stdout.decode("utf-8"))]


def _import_root(work: Path, path: str) -> str:
    """Return the folder Python must search to import a file by its canonical name, such as src."""
    parts = path_parts(path)
    depth = len(canonical_name(work, path).split("."))
    return "/".join(parts[:len(parts) - depth]) or "."
