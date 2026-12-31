"""Compare the syntax tree of each moved Python definition before and after a move."""

from __future__ import annotations

import ast
import copy
from pathlib import Path

from codeseams.moves.move_python import Move
from codeseams.proving.proof_names import Resolver, Spelled, bound_inside, inner_imports


def tree_snapshot(work: Path, moves: list[Move]) -> dict[str, list[str]]:
    """Return the tree of every definition the moves will carry, keyed by old file and name.

    A tree is ast.dump without positions, so comments, blank lines and spacing do not count, while names,
    docstrings and every other string do. Each name read is spelled as the definition it points at, so
    core.check, check imported from core and an alias of it are the same, and pointing elsewhere is not.
    """
    resolver = Resolver(work, moves)
    snapshot: dict[str, list[str]] = {}
    for plan_move in moves:
        for source, names in plan_move.sources:
            found = definition_trees(work, source, resolver)
            for name in names:
                snapshot[f"{source}::{name}"] = found.get(name, [])
    return snapshot


def defined_names(path: Path) -> set[str]:
    """Return the names a file defines at module level, or none when it does not parse."""
    try:
        tree = ast.parse(path.read_bytes(), filename=str(path))
    except (OSError, SyntaxError, ValueError):
        return set()
    return {name for name, _ in _definitions(tree.body)}


def definition_trees(work: Path, path: str, resolver: Resolver) -> dict[str, list[str]]:
    """Map each name a file defines at module level to the spelled trees of the statements that define it."""
    try:
        tree = ast.parse((work / path).read_bytes(), filename=path)
    except (OSError, SyntaxError, ValueError):
        return {}
    definitions = _definitions(tree.body)
    names = resolver.names(path, tree, [name for name, _ in definitions])
    found: dict[str, list[str]] = {}
    for name, node in definitions:
        spelled = Spelled(resolver, {**names, **inner_imports(path, node)}, bound_inside(node)).visit(_copy(node))
        found.setdefault(name, []).append(ast.dump(spelled, include_attributes=False))
    return found


def _copy(node: ast.stmt) -> ast.stmt:
    """Return a fresh copy of one statement, so spelling it never changes the parsed file."""
    return copy.deepcopy(node)


def _definitions(statements: list[ast.stmt]) -> list[tuple[str, ast.stmt]]:
    """Find functions, classes and assigned names at module scope, inside if, try and with blocks too."""
    result: list[tuple[str, ast.stmt]] = []
    for node in statements:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            result.append((node.name, node))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            result.extend((name, node) for target in targets for name in _bound(target))
        else:
            for field in ("body", "orelse", "finalbody", "handlers"):
                result.extend(_definitions(_statements(getattr(node, field, []))))
    return result


def _statements(children: list[ast.AST]) -> list[ast.stmt]:
    """Return the statements inside a block, opening except handlers into their bodies."""
    flat: list[ast.stmt] = []
    for child in children:
        flat.extend(child.body if isinstance(child, ast.ExceptHandler) else [child])
    return flat


def _bound(target: ast.AST) -> list[str]:
    """Return the plain names an assignment target binds."""
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        return [name for element in target.elts for name in _bound(element)]
    return []


def compare_trees(work: Path, moves: list[Move], before: dict[str, list[str]]) -> tuple[int, list[str]]:
    """Return how many moved definitions were compared and one line for each that is not the same."""
    problems: list[str] = []
    resolver = Resolver(work, moves)
    for plan_move in moves:
        after = definition_trees(work, plan_move.target, resolver)
        for source, names in plan_move.sources:
            for name in names:
                problem = _difference(f"{source}::{name}", f"{plan_move.target}::{name}", before, after.get(name))
                if problem:
                    problems.append(problem)
    return len(before), problems


def _difference(old: str, new: str, before: dict[str, list[str]], after: list[str] | None) -> str:
    """Say how one moved definition differs, or return an empty string when its tree is the same."""
    if not before.get(old):
        return f"{old} was not found before the move"
    if not after:
        return f"{old} has no match at {new} after the move"
    if before[old] != after:
        return f"{old} and {new} have different syntax trees"
    return ""
