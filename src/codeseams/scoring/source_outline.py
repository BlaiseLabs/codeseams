"""Cut a long source file down to its definitions and their docstrings, so it fits in one model prompt."""

from __future__ import annotations

import ast
import re

DEFINITION_LINE = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function|class|const|let|var)\s+[A-Za-z_$]")
COMMENT_LINE = re.compile(r"^\s*(?://|/\*|\*)")
ELIDED = "..."


def outline(text: str, python: bool, limit: int, kept_lines: tuple[int, ...] = ()) -> str:
    """Return the text as it is when it fits in limit characters, else its definitions and docstrings, cut to fit.

    For JS and TS, *kept_lines* are the 1-based lines the Node helper chose. Without them a line pattern guesses.
    """
    if len(text) <= limit:
        return text
    if python:
        short = _python_outline(text)
    elif kept_lines:
        lines = text.splitlines()
        short = "\n".join(lines[number - 1] for number in kept_lines if 0 < number <= len(lines))
    else:
        short = _script_outline(text)
    return short[:limit]


def _python_outline(text: str) -> str:
    """Keep the module docstring, top-level assignments, and each definition's header and docstring."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    lines = text.splitlines()
    parts = _docstring_lines(tree, lines)
    for node in tree.body:
        parts.extend(_node_outline(node, lines))
    return "\n".join(parts)


def _node_outline(node: ast.stmt, lines: list[str]) -> list[str]:
    """Outline one top-level statement. A class keeps the headers and docstrings of its methods too."""
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
        return lines[node.lineno - 1:node.lineno]
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return []
    parts = _header_lines(node, lines) + _docstring_lines(node, lines)
    if isinstance(node, ast.ClassDef):
        for child in node.body:
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                parts.extend(_header_lines(child, lines) + _docstring_lines(child, lines))
    indent = re.match(r"\s*", parts[-1]).group(0) if parts else ""
    return parts + [indent + "    " + ELIDED]


def _header_lines(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef, lines: list[str]) -> list[str]:
    """Return a definition's decorators and signature, up to the first line of its body."""
    start = min([node.lineno, *(item.lineno for item in node.decorator_list)])
    end = max(node.body[0].lineno - 1, node.lineno)
    return lines[start - 1:end]


def _docstring_lines(node: ast.AST, lines: list[str]) -> list[str]:
    """Return the source lines of a module, class or function docstring, or nothing."""
    body = getattr(node, "body", [])
    if not body or ast.get_docstring(node, clean=False) is None:
        return []
    first = body[0]
    return lines[first.lineno - 1:first.end_lineno]


def _script_outline(text: str) -> str:
    """Keep each JavaScript or TypeScript definition line and the comment lines just above it."""
    lines = text.splitlines()
    kept: set[int] = set()
    for index, line in enumerate(lines):
        if not DEFINITION_LINE.match(line):
            continue
        kept.add(index)
        above = index - 1
        while above >= 0 and COMMENT_LINE.match(lines[above]):
            kept.add(above)
            above -= 1
    return "\n".join(lines[index] for index in sorted(kept))
