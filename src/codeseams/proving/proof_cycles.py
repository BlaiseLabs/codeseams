"""Find the import cycles between Python files, to show a move added none."""

from __future__ import annotations

import ast
from pathlib import Path

from codeseams.moves.move_paths import module_names, resolve
from codeseams.planning.module_cycles import close, components, grouped, rotate


def import_graph(work: Path, files: list[str]) -> dict[str, list[str]]:
    """Map each Python file to the files it imports when it loads.

    Imports inside functions and under `if TYPE_CHECKING` do not run at load time, so they are left out.
    """
    known: dict[str, str] = {}
    for path in sorted(files):
        for name in sorted(module_names(work, path)):
            known.setdefault(name, path)
    graph: dict[str, set[str]] = {path: set() for path in files}
    for path in files:
        try:
            tree = ast.parse((work / path).read_bytes(), filename=path)
        except (OSError, SyntaxError, ValueError):
            continue
        for node in _load_time_imports(tree):
            graph[path].update(target for target in _targets(path, node, known) if target != path)
    return {path: sorted(targets) for path, targets in sorted(graph.items())}


def _load_time_imports(node: ast.AST) -> list[ast.Import | ast.ImportFrom]:
    """Return the import statements that run when the file loads."""
    found: list[ast.Import | ast.ImportFrom] = []
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.Import, ast.ImportFrom)):
            found.append(child)
        elif isinstance(child, ast.If) and _type_checking(child.test):
            found.extend(item for statement in child.orelse for item in _load_time_imports_of(statement))
        elif not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            found.extend(_load_time_imports(child))
    return found


def _load_time_imports_of(statement: ast.stmt) -> list[ast.Import | ast.ImportFrom]:
    """Return the load-time imports in one statement, the statement itself included."""
    if isinstance(statement, (ast.Import, ast.ImportFrom)):
        return [statement]
    return [] if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) else _load_time_imports(statement)


def _type_checking(test: ast.expr) -> bool:
    """Say whether an if test is TYPE_CHECKING or typing.TYPE_CHECKING."""
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")


def _targets(path: str, node: ast.Import | ast.ImportFrom, known: dict[str, str]) -> list[str]:
    """Return the files in the repository one import statement loads."""
    if isinstance(node, ast.Import):
        return [found for alias in node.names if (found := _longest(alias.name, known))]
    base = resolve(path, node.module, node.level)
    targets = []
    for alias in node.names:
        submodule = f"{base}.{alias.name}" if base else alias.name
        if alias.name != "*" and submodule in known:
            targets.append(known[submodule])
        elif base in known:
            targets.append(known[base])
    return targets


def _longest(dotted: str, known: dict[str, str]) -> str | None:
    """Return the file of the longest leading part of a dotted name that is a repository module."""
    parts = dotted.split(".")
    for end in range(len(parts), 0, -1):
        found = known.get(".".join(parts[:end]))
        if found:
            return found
    return None


def cycles(graph: dict[str, list[str]]) -> list[frozenset[str]]:
    """Return each group of files that import each other in a loop, as a set of file paths."""
    groups = grouped(components(graph))
    return sorted((frozenset(members) for members in groups.values() if len(members) > 1), key=sorted)


def new_cycles(before: list[frozenset[str]], graph: dict[str, list[str]]) -> list[list[str]]:
    """Return one loop of files for each cycle after the move that is not inside a cycle from before.

    The loop runs through an import that no old cycle held, so it names the new file or the new link.
    """
    component = components(graph)
    loops = []
    for group in cycles(graph):
        if any(group <= old for old in before):
            continue
        source, target = _new_link(group, before, graph)
        loops.append(list(rotate(close(source, target, graph, component))))
    return loops


def _new_link(group: frozenset[str], before: list[frozenset[str]], graph: dict[str, list[str]]) -> tuple[str, str]:
    """Return the first import inside a group whose two files did not share a cycle before.

    One always exists. If every import in a loop stayed inside one old cycle, the whole group would sit inside it.
    """
    for source in sorted(group):
        for target in graph[source]:
            if target in group and not any(source in old and target in old for old in before):
                return source, target
    raise ValueError("every import in this cycle was inside an old cycle")


def arrow(loop: list[str]) -> str:
    """Write a loop of files as a -> b -> a."""
    return " -> ".join([*loop, loop[0]])
