"""Count a module's code lines and find the one line that says what it is for."""

from __future__ import annotations

import ast
import io
import re
import tokenize

from codeseams.package_map.purpose import comment_body

USE_LIMIT = 120
NO_DESCRIPTION = "no description"
_NOT_CODE = frozenset({tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT,
                       tokenize.ENCODING, tokenize.ENDMARKER})
_ENCODING = re.compile(r"coding[:=]")
_LICENSE = re.compile(r"(?i)\b(license|licence|copyright|spdx|all rights reserved)\b|\(c\)")
# Comments meant for tools, such as `@ts-check`, `eslint-disable` or `@module`, say nothing about the module.
_TOOL_COMMENT = re.compile(r"(?i)^(@|eslint|prettier|jshint|jscs|istanbul|c8\b|global\b|#region|#endregion|use strict)")


def code_lines(text: str, tree: ast.Module) -> int:
    """Count lines that hold code. Blank lines, comments and docstrings do not count."""
    lines: set[int] = set()
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type not in _NOT_CODE:
                lines.update(range(token.start[0], token.end[0] + 1))
    except (tokenize.TokenError, IndentationError):
        return 0
    return len(lines - _docstring_lines(tree))


def _docstring_lines(tree: ast.Module) -> set[int]:
    """Return the line numbers of the module, class and function docstrings."""
    lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) or not node.body:
            continue
        first = node.body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
            lines.update(range(first.lineno, first.end_lineno + 1))
    return lines


def written_use(text: str, tree: ast.Module) -> str | None:
    """Return the first non-blank line of the module docstring, else of the leading comment, cut to 120 characters."""
    docstring = ast.get_docstring(tree)
    if docstring:
        line = next((item.strip() for item in docstring.splitlines() if item.strip()), "")
        return shorten(line) if line else None
    return _leading_comment(text)


def _leading_comment(text: str) -> str | None:
    """Return the first useful line of the comments at the top, skipping shebang, encoding and license lines."""
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if not line.startswith("#"):
            return None
        body = line.lstrip("#").strip()
        if not body or line.startswith("#!") or _ENCODING.search(body) or _LICENSE.search(body):
            continue
        return shorten(body)
    return None


def comment_use(comments: list[str]) -> str | None:
    """Return the first useful line of a JS or TS file's leading comments, skipping license and tool comments."""
    for comment in comments:
        body = comment_body(comment)
        if _LICENSE.search(body):
            continue
        for raw in body.splitlines():
            line = raw.strip()
            if line and not _TOOL_COMMENT.search(line):
                return shorten(line)
    return None


def shorten(line: str) -> str:
    """Keep a line within 120 characters. A longer one is cut and ends in ..., which counts in the 120."""
    line = " ".join(line.split())
    return line if len(line) <= USE_LIMIT else line[:USE_LIMIT - 3].rstrip() + "..."


def model_use(answer: str) -> str | None:
    """Accept a model answer only when it is one non-empty line."""
    line = answer.strip().strip('"').strip()
    if not line or "\n" in line:
        return None
    return shorten(line)
