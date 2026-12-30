"""Map what is inside a very long function, so a reader can jump to a part instead of scrolling.

Seams doesn't break these functions up. Their parts share the function's own values, so it would be a rewrite and not a
move. In the test behind this a list of parts and line numbers helped a reader as much as broken-up code did.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

LONG = 300  # lines
PART = 10  # lines. Shorter parts are quicker read than listed
SHOWN = 30


def python_long(path: Path) -> list[dict[str, Any]]:
    """Return each very long function or method of a Python file with the named functions and classes inside it."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = [(node.name, node) for node in tree.body if _is_function(node)]
    found += [(f"{owner.name}.{node.name}", node) for owner in tree.body if isinstance(owner, ast.ClassDef)
              for node in owner.body if _is_function(node)]
    return [{"name": name, "line": node.lineno, "lines": _lines(node), "parts": [
        {"name": item.name, "line": item.lineno, "lines": _lines(item)} for item in ast.walk(node)
        if item is not node and (_is_function(item) or isinstance(item, ast.ClassDef)) and _lines(item) >= PART]}
        for name, node in found if _lines(node) >= LONG]


def js_long(pieces: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return each very long function among a JS or TS file's top-level pieces, with the parts the helper found."""
    return [{"name": piece["names"][0], "line": piece["line"], "lines": piece["lines"], "parts": piece["inside"]}
            for piece in pieces if piece["kind"] == "function" and piece["lines"] >= LONG and piece["names"]]


def show_long(found: list[dict[str, Any]]) -> list[str]:
    """Print the map, one line per part in the order they are written."""
    lines: list[str] = []
    for item in found:
        lines += ["", f"INSIDE {item['name']}, {item['lines']:,} lines from line {item['line']:,}"]
        if not item["parts"]:
            lines.append("  No named parts inside. A comment at the start of each step would give a reader something to jump to.")
        parts = sorted(item["parts"], key=lambda part: part["line"])
        lines += [f"  line {part['line']:>6,}  {part['name']}, {part['lines']:,} lines" for part in parts[:SHOWN]]
        if len(parts) > SHOWN:
            lines.append(f"  and {len(parts) - SHOWN} more. --json lists them all.")
    return lines


def _is_function(node: ast.AST) -> bool:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))


def _lines(node: ast.AST) -> int:
    return node.end_lineno - node.lineno + 1
