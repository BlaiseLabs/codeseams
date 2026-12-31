"""Prove a JavaScript or TypeScript move changed nothing: the same definition trees, old imports and no new cycle."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from codeseams.js_files.js_helper import run_helper
from codeseams.js_files.js_paths import SpecifierResolver
from codeseams.moves.move_python import Move
from codeseams.planning.plan_js import export_graph
from codeseams.source_files import JS_SUFFIXES, is_js


@dataclass
class JsFacts:
    """What the helper read in one tree: each file's facts, how names lead to definitions and what loads what."""

    files: dict[str, dict[str, Any]]
    graph: Any
    loads: dict[str, list[str]]

    def leads_to(self, path: str, name: str) -> set[str]:
        """Return the definitions *path* exports as *name*, as `file::name`, following re-exports."""
        if path not in self.files:
            return set()
        return {identifier.partition("@")[0] for identifier in self.graph.exported(path, name, set())}

    def trees(self, path: str, name: str) -> list[str]:
        """Return the syntax trees of the statements that define *name* in *path*."""
        return self.files.get(path, {}).get("trees", {}).get(name, [])


@dataclass
class JsSnapshot:
    """What the starting commit gave for the JS and TS moves.

    *names* holds (old file, name, new file or empty) for every name an old file exported, and *expected* the
    definitions each one must lead to after the move, from its old path and from its new one.
    """

    trees: dict[str, list[str]] = field(default_factory=dict)
    names: list[tuple[str, str, str]] = field(default_factory=list)
    expected: dict[tuple[str, str], set[str]] = field(default_factory=dict)
    loads: dict[str, list[str]] = field(default_factory=dict)


def js_moves(moves: list[Move]) -> list[Move]:
    """Return the moves of JS and TS definitions."""
    return [plan_move for plan_move in moves if is_js(plan_move.target)]


def python_moves(moves: list[Move]) -> list[Move]:
    """Return the moves of Python definitions."""
    return [plan_move for plan_move in moves if not is_js(plan_move.target)]


def js_snapshot(work: Path, moves: list[Move]) -> JsSnapshot | None:
    """Read the starting commit for the JS and TS moves, or return None when there are none, so Node never starts."""
    moves = js_moves(moves)
    if not moves:
        return None
    wanted: dict[str, list[str]] = {}
    moved: dict[tuple[str, str], str] = {}
    for plan_move in moves:
        for source, names in plan_move.sources:
            wanted.setdefault(source, []).extend(names)
            moved.update({(source, name): plan_move.target for name in names})
    facts = read_facts(work, wanted)
    snapshot = JsSnapshot(loads=facts.loads)
    snapshot.trees = {f"{source}::{name}": facts.trees(source, name) for source, names in wanted.items()
                      for name in names}
    for source in sorted(wanted):
        for name in facts.files.get(source, {}).get("exported", []):
            before = facts.leads_to(source, name)
            if before:
                snapshot.names.append((source, name, moved.get((source, name), "")))
                snapshot.expected[(source, name)] = {_moved_id(item, moved) for item in before}
    return snapshot


def _moved_id(identifier: str, moved: dict[tuple[str, str], str]) -> str:
    """Return where a definition lives after the moves, as `file::name`."""
    path, _, name = identifier.partition("::")
    return f"{moved.get((path, name), path)}::{name}"


def js_after(work: Path, moves: list[Move]) -> JsFacts | None:
    """Read the branch tip for the JS and TS moves, with the trees of each moved definition in its new file."""
    moves = js_moves(moves)
    if not moves:
        return None
    wanted: dict[str, list[str]] = {}
    for plan_move in moves:
        wanted.setdefault(plan_move.target, []).extend(name for _, names in plan_move.sources for name in names)
    return read_facts(work, wanted)


def read_facts(work: Path, wanted: dict[str, list[str]]) -> JsFacts:
    """Ask the helper about every JS and TS file git tracks in *work*, with the trees of the wanted names."""
    texts = []
    for path in _tracked(work):
        try:
            texts.append({"path": path, "text": (work / path).read_bytes().decode("utf-8")})
        except (OSError, UnicodeDecodeError):
            continue
    answer = run_helper("proof", {"files": texts, "names": wanted})
    files = {item["path"]: item for item in answer["files"] if "error" not in item}
    resolver = SpecifierResolver(work, files)
    loads = {path: sorted({found for spec in item.get("runtime", []) if (found := resolver.resolve(path, spec))}
                          - {path}) for path, item in sorted(files.items())}
    return JsFacts(files, export_graph(resolver, files), loads)


def _tracked(work: Path) -> list[str]:
    """Return the JS and TS files git tracks in *work*, leaving out declaration files, which never run."""
    patterns = [f"*{suffix}" for suffix in JS_SUFFIXES]
    listed = subprocess.run(["git", "ls-files", "-z", "--", *patterns], cwd=work, capture_output=True, check=True)
    return sorted(path for path in listed.stdout.decode("utf-8").split("\0") if path and not path.endswith(".d.ts"))


def compare_js_trees(moves: list[Move], before: JsSnapshot, after: JsFacts) -> tuple[int, list[str]]:
    """Return how many moved JS and TS definitions were compared and one line for each that is not the same."""
    problems = []
    for plan_move in js_moves(moves):
        for source, names in plan_move.sources:
            for name in names:
                old, new = f"{source}::{name}", f"{plan_move.target}::{name}"
                trees = after.trees(plan_move.target, name)
                if not before.trees.get(old):
                    problems.append(f"{old} was not found before the move")
                elif not trees:
                    problems.append(f"{old} has no match at {new} after the move")
                elif trees != before.trees[old]:
                    problems.append(f"{old} and {new} have different syntax trees")
    return len(before.trees), problems


def compare_js_imports(before: JsSnapshot, after: JsFacts) -> list[str]:
    """Return one line for each old JS or TS import that no longer leads to the same definition."""
    problems = []
    for source, name, target in before.names:
        expected = before.expected[(source, name)]
        for path in (source, target) if target else (source,):
            found = after.leads_to(path, name)
            if not found:
                problems.append(f"{path} no longer exports {name}")
            elif found != expected:
                problems.append(f"{name} from {path} leads to {', '.join(sorted(found))}, not "
                                f"{', '.join(sorted(expected))}")
    return problems
