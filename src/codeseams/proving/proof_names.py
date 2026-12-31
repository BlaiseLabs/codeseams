"""Spell each name a moved definition reads as the definition it points at, so a pure respelling compares equal."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import TYPE_CHECKING

from codeseams.moves.move_paths import canonical_name, module_names, resolve

if TYPE_CHECKING:
    from codeseams.moves.move_python import Move

_BLOCKS = ("body", "orelse", "finalbody", "handlers")


class Resolver:
    """Know every file the moves touch, so a name read before and after a move spells the same definition."""

    def __init__(self, root: Path, moves: list[Move]) -> None:
        self.root = root
        paths = sorted({path for item in moves for path in [item.target, *(source for source, _ in item.sources)]})
        self.modules: dict[str, str] = {}
        for path in paths:
            for name in sorted(module_names(root, path)):
                self.modules.setdefault(name, canonical_name(root, path))
        self.back = {f"{canonical_name(root, item.target)}.{name}": f"{canonical_name(root, source)}.{name}"
                     for item in moves for source, names in item.sources for name in names}

    def spell(self, dotted: str) -> str:
        """Return one dotted reference with its module spelled one way and a moved name spelled at its old home."""
        parts = dotted.split(".")
        for end in range(len(parts), 0, -1):
            prefix = ".".join(parts[:end])
            if prefix in self.modules:
                parts = [*self.modules[prefix].split("."), *parts[end:]]
                break
        for end in range(len(parts), 0, -1):
            prefix = ".".join(parts[:end])
            if prefix in self.back:
                return ".".join([self.back[prefix], *parts[end:]])
        return ".".join(parts)

    def names(self, path: str, tree: ast.Module, own: list[str]) -> dict[str, str]:
        """Map each module-level name of one file to the dotted reference it stands for."""
        module = canonical_name(self.root, path)
        found = {name: f"{module}.{name}" for name in own}
        for node in _module_scope(tree.body):
            if isinstance(node, ast.Import):
                found.update((alias.asname, alias.name) if alias.asname else (alias.name.split(".")[0],) * 2
                             for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = resolve(path, node.module, node.level)
                found.update((alias.asname or alias.name, f"{base}.{alias.name}" if base else alias.name)
                             for alias in node.names if alias.name != "*")
        return found


def _module_scope(statements: list[ast.stmt]) -> list[ast.stmt]:
    """Return the statements run at module scope, opening if, try and with blocks but not functions or classes."""
    found: list[ast.stmt] = []
    for node in statements:
        found.append(node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for field in _BLOCKS:
            for child in getattr(node, field, []):
                found.extend(_module_scope(child.body if isinstance(child, ast.ExceptHandler) else [child]))
    return found


def inner_imports(path: str, node: ast.AST) -> dict[str, str]:
    """Map each name an import inside a definition binds to the dotted reference it stands for."""
    found: dict[str, str] = {}
    for child in ast.walk(node):
        if isinstance(child, ast.ImportFrom):
            base = resolve(path, child.module, child.level)
            found.update((alias.asname or alias.name, f"{base}.{alias.name}" if base else alias.name)
                         for alias in child.names if alias.name != "*")
        elif isinstance(child, ast.Import):
            found.update((alias.asname, alias.name) if alias.asname else (alias.name.split(".")[0],) * 2
                         for alias in child.names)
    return found


def bound_inside(node: ast.AST) -> set[str]:
    """Return every name a definition binds inside itself other than by import, so it never means a module name."""
    bound: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and not isinstance(child.ctx, ast.Load):
            bound.add(child.id)
        elif isinstance(child, ast.arg):
            bound.add(child.arg)
        elif _binds_name(child) and child is not node:
            bound.add(child.name)  # type: ignore[attr-defined]
    return bound


def _binds_name(node: ast.AST) -> bool:
    """Say whether a node binds its own name: a nested function or class, or an except clause with as."""
    scoped = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    return scoped or (isinstance(node, ast.ExceptHandler) and bool(node.name))


class Spelled(ast.NodeTransformer):
    """Replace each read of a module-level name, and attribute chains on it, with the definition it points at."""

    def __init__(self, resolver: Resolver, names: dict[str, str], bound: set[str]) -> None:
        self.resolver, self.names, self.bound = resolver, names, bound

    def visit_ImportFrom(self, node: ast.ImportFrom) -> ast.AST | None:
        """Drop an import inside a definition. inner_imports already spelled the names it binds."""
        return node if any(alias.name == "*" for alias in node.names) else None

    def visit_Import(self, node: ast.Import) -> None:
        """Drop an import inside a definition. inner_imports already spelled the names it binds."""

    def visit_Name(self, node: ast.Name) -> ast.AST:
        """Spell a free name by where it points."""
        if node.id in self.bound or node.id not in self.names:
            return node
        return ast.Name(id=self.resolver.spell(self.names[node.id]), ctx=node.ctx)

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        """Spell a.b.c by where a points, so core.f and f imported from core read the same."""
        chain: list[str] = []
        inner: ast.AST = node
        while isinstance(inner, ast.Attribute):
            chain.insert(0, inner.attr)
            inner = inner.value
        if isinstance(inner, ast.Name) and inner.id in self.names and inner.id not in self.bound:
            dotted = ".".join([self.names[inner.id], *chain])
            return ast.Name(id=self.resolver.spell(dotted), ctx=node.ctx)
        return self.generic_visit(node)
