"""Find every function in one Python, JavaScript or TypeScript file with its line range, complexity and length."""

from __future__ import annotations

import ast
from dataclasses import dataclass

from codeseams.js_files.js_helper import run_helper
from codeseams.scoring.structure import cognitive_complexity, function_nodes
from codeseams.source_files import is_js

_JS_COMMENT_STARTS = ("//", "/*", "*")


@dataclass(frozen=True)
class Measure:
    """One function. Lines run from *start* to *end*, 1-based and inclusive, decorators included."""

    name: str
    start: int
    end: int
    complexity: int
    lines: int


class NotParsed(Exception):
    """The file text does not parse, so its functions cannot be measured."""


def measure(path: str, text: str) -> dict[str, Measure]:
    """Return the file's functions by qualified name, such as Parser.read. Node starts only for a JS or TS file."""
    return _measure_js(path, text) if is_js(path) else _measure_python(path, text)


def _measure_python(path: str, text: str) -> dict[str, Measure]:
    """Measure the functions of a Python file, nested ones under their parent's name."""
    try:
        tree = ast.parse(text, filename=path)
    except SyntaxError as error:
        raise NotParsed(f"line {error.lineno}, {error.msg}") from error
    lines = text.splitlines()
    found = {}
    for node, name in function_nodes(tree):
        start = min([node.lineno] + [decorator.lineno for decorator in node.decorator_list])
        found[name] = Measure(name, start, node.end_lineno, cognitive_complexity(node), _python_length(node, lines))
    return found


def _python_length(node: ast.FunctionDef, lines: list[str]) -> int:
    """Count non-blank, non-comment lines from the signature to the end of the body, leaving the docstring out."""
    skipped: set[int] = set()
    first = node.body[0]
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
        skipped = set(range(first.lineno, first.end_lineno + 1))
    counted = range(node.lineno, node.end_lineno + 1)
    return sum(1 for number in counted if number not in skipped and _is_code(lines[number - 1], ("#",)))


def _is_code(line: str, comment_starts: tuple[str, ...]) -> bool:
    """Say whether a line holds code, not blank space or a comment alone."""
    stripped = line.strip()
    return bool(stripped) and not stripped.startswith(comment_starts)


def _measure_js(path: str, text: str) -> dict[str, Measure]:
    """Measure the functions of a JS or TS file through the Node helper, which scores them as the score does."""
    answer = run_helper("structure", {"files": [{"path": path, "text": text}]})["files"][0]
    if "error" in answer:
        raise NotParsed(str(answer["error"]))
    lines = text.splitlines()
    found = {}
    for item in answer["functions"]:
        start, end = item["line"], item["line"] + item["lines"] - 1
        length = sum(1 for line in lines[start - 1:end] if _is_code(line, _JS_COMMENT_STARTS))
        found[item["name"]] = Measure(item["name"], start, end, item["complexity"], length)
    return found
