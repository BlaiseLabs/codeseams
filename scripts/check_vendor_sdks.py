"""Reject model vendor SDK imports from the Seams core."""

from __future__ import annotations

import argparse
import ast
import json
import re
from pathlib import Path

CORE_PATHS = ("src/codeseams", "packages", "js", "npm/helper")
JS_SUFFIXES = {".js", ".mjs", ".cjs", ".ts", ".tsx"}
JS_IMPORTS = (
    re.compile(r"\b(?:require|import)\s*\(\s*(['\"])([^'\"]+)\1\s*\)"),
    re.compile(r"\bimport\s*(['\"])([^'\"]+)\1"),
    re.compile(
        r"\bimport\s+(?:type\s+)?(?:(?:[\w$]+(?:\s*,\s*)?)?"
        r"(?:\*\s+as\s+[\w$]+|{[\s\S]*?})|[\w$]+)\s+from\s*(['\"])([^'\"]+)\1"
    ),
    re.compile(r"\bexport\s+(?:\*\s*(?:as\s+[\w$]+)?|{[\s\S]*?})\s+from\s*(['\"])([^'\"]+)\1"),
)


def denied(name: str, names: list[str], language: str) -> bool:
    """Say whether a module name is a denied SDK or one of its submodules."""
    for denied_name in names:
        if name == denied_name or name.startswith((f"{denied_name}.", f"{denied_name}/")):
            return True
        if language == "python" and denied_name == "langchain" and name.startswith("langchain_"):
            return True
    return False


def python_imports(path: Path) -> list[tuple[int, str]]:
    """Find static and literal dynamic imports in one Python file."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    dynamic_names = _dynamic_import_names(tree)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            found.extend((node.lineno, _joined_import(node.module, alias.name)) for alias in node.names)
        elif isinstance(node, ast.Call):
            name = _call_name(node.func, dynamic_names)
            value = _literal_argument(node)
            if name in {"importlib.import_module", "import_module", "__import__", "builtins.__import__"} and value is not None:
                found.append((node.lineno, value))
    return found


def _dynamic_import_names(tree: ast.AST) -> dict[str, str]:
    """Map local aliases for the standard-library dynamic import functions."""
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            wanted = {"importlib", "builtins"}
        elif isinstance(node, ast.ImportFrom) and node.module in {"importlib", "builtins"}:
            wanted = {"import_module", "__import__"}
        else:
            continue
        names.update({alias.asname or alias.name: alias.name for alias in node.names if alias.name in wanted})
    return names


def _joined_import(module: str | None, name: str) -> str:
    """Resolve ``from package import child`` into the imported module path."""
    return f"{module}.{name}" if module else name


def _call_name(node: ast.expr, aliases: dict[str, str]) -> str | None:
    """Return a dotted call name when it can be read without executing code."""
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return f"{aliases.get(node.value.id, node.value.id)}.{node.attr}"
    return None


def _literal_argument(node: ast.Call) -> str | None:
    """Return a literal module name argument, if one is present."""
    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
        return node.args[0].value
    for keyword in node.keywords:
        if keyword.arg == "name" and isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, str):
            return keyword.value.value
    return None


def javascript_imports(path: Path) -> list[tuple[int, str]]:
    """Find literal ES module, CommonJS, and dynamic imports in one JS file."""
    text = path.read_text(encoding="utf-8")
    return [
        (text.count("\n", 0, match.start()) + 1, match.group(2))
        for pattern in JS_IMPORTS
        for match in pattern.finditer(text)
    ]


def findings(root: Path, denylist: dict[str, list[str]]) -> list[str]:
    """Return every forbidden SDK import in the core source trees."""
    problems: list[str] = []
    for relative in CORE_PATHS:
        directory = root / relative
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*")):
            imports, language = _imports(path)
            problems.extend(f"{path.relative_to(root)}:{line}: forbidden vendor SDK import {name!r}"
                            for line, name in imports if denied(name, denylist[language], language))
    return problems


def _imports(path: Path) -> tuple[list[tuple[int, str]], str]:
    """Return a file's imports and its language. A file in neither language has none."""
    if path.suffix == ".py":
        return python_imports(path), "python"
    return (javascript_imports(path) if path.suffix in JS_SUFFIXES else []), "javascript"


def main(arguments: list[str] | None = None) -> int:
    """Check the repository root and return a shell-friendly status."""
    parser = argparse.ArgumentParser(description="Reject vendor SDK imports in the Seams core.")
    parser.add_argument("--root", type=Path, default=Path(__file__).parents[1])
    parser.add_argument("--deny-list", type=Path, default=Path(__file__).parents[1] / ".ci/vendor-sdk-denylist.json")
    options = parser.parse_args(arguments)
    denylist = json.loads(options.deny_list.read_text(encoding="utf-8"))
    problems = findings(options.root.resolve(), denylist)
    if problems:
        print("\n".join(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
