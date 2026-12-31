"""Read, render, and tidy import statements while splitting Python files."""

from __future__ import annotations

import ast
import re

from codeseams.split.style import Style


def bound_names(stmt: ast.stmt) -> set[str]:
    """Return the names a top-level statement binds, including simple nested blocks."""
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {stmt.name}
    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        return {(a.asname or a.name.split(".")[0]) for a in stmt.names if a.name != "*"}
    if isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        return {name.id for target in targets for name in ast.walk(target) if isinstance(name, ast.Name)}
    if isinstance(stmt, (ast.Try, ast.If, ast.With)):
        return set().union(*map(bound_names, _inner_statements(stmt)))
    return set()


def _inner_statements(stmt: ast.stmt) -> list[ast.stmt]:
    """Return the statements directly inside every branch of a try, if or with."""
    branches = [stmt, *getattr(stmt, "handlers", [])]
    return [inner for branch in branches for part in ("body", "orelse", "finalbody") for inner in getattr(branch, part, [])]


def import_line(stmt: ast.stmt, name: str) -> str:
    """Render the one imported name *name* from an import statement."""
    if isinstance(stmt, ast.Import):
        alias = next(alias for alias in stmt.names if (alias.asname or alias.name.split(".")[0]) == name)
        return f"import {alias.name}" + (f" as {alias.asname}" if alias.asname else "")
    alias = next(alias for alias in stmt.names if (alias.asname or alias.name) == name)
    return "from " + "." * stmt.level + (stmt.module or "") + f" import {alias.name}" + (
        f" as {alias.asname}" if alias.asname else ""
    )


def merge_imports(lines: list[str]) -> list[str]:
    """Merge compatible imports, with plain then absolute then relative imports."""
    merged: dict[str, list[str]] = {}
    plain = []
    for line in lines:
        match = re.match(r"from (\S+) import (.+)", line)
        if match:
            merged.setdefault(match.group(1), []).append(match.group(2))
        else:
            plain.append(line)
    order = sorted(merged, key=lambda key: (key.startswith("."), key))
    return sorted(set(plain)) + [
        f"from {key} import {', '.join(sorted(set(merged[key]), key=lambda name: (name.lower(), name.swapcase())))}"
        for key in order
    ]


def marked_import(frm: str, names: list[str], comment: str = "# noqa: F401") -> str:
    """Render an intentionally retained import in a form linters recognize."""
    return f"{frm} import (  {comment}\n" + "".join(f"    {name},\n" for name in names) + ")"


def wrap_import(line: str, style: Style | None = None) -> str:
    """Wrap a long from-import in parentheses."""
    if len(line) <= (style or Style()).width or " import " not in line:
        return line
    left, right = line.split(" import ", 1)
    return f"{left} import (\n" + "".join(f"    {item.strip()},\n" for item in right.split(",")) + ")"


def used_names(tree: ast.Module) -> set[str]:
    """Return code and string-annotation names used by a module."""
    out = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    annotations = [arg.annotation for arg in ast.walk(tree) if isinstance(arg, ast.arg) and arg.annotation is not None]
    annotations += [
        node.returns
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns
    ]
    annotations += [node.annotation for node in ast.walk(tree) if isinstance(node, ast.AnnAssign)]
    for annotation in annotations:
        for constant in ast.walk(annotation):
            if isinstance(constant, ast.Constant) and isinstance(constant.value, str):
                try:
                    out |= {
                        node.id
                        for node in ast.walk(ast.parse(constant.value, mode="eval"))
                        if isinstance(node, ast.Name)
                    }
                except SyntaxError:
                    pass
    return out
