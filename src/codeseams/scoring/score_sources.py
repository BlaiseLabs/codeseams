"""Read the Python, JavaScript and TypeScript files a guessing score draws questions from and counts lines in."""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from codeseams.js_files.js_helper import HelperError
from codeseams.scoring.score_js import js_score_facts
from codeseams.scoring.structure_js import readable_text
from codeseams.source_files import is_js, physical_line_count, source_paths

NO_PURPOSE = "No one-line purpose is available."
# Questions are about what the code does, so test files stay out of the score unless include_tests is set, the
# rule the structure facts use. Ignored, vendored, minified and environment files never count.


@dataclass(frozen=True)
class SourceFile:
    """Keep the small amount of source information a score needs."""

    path: str
    lines: int
    purpose: str
    definitions: tuple[str, ...]
    text: str
    outline_lines: tuple[int, ...] = ()
    places: tuple[tuple[str, int], ...] = ()  # where each name starts in a JS or TS file. Python ones are read when asked.


class ScoreError(Exception):
    """A guessing score cannot be made from the available project or model answers."""


def source_files(
    root: Path, warn: Callable[[str], None] | None = None, include_tests: bool = False,
) -> list[SourceFile]:
    """Return the scanned source files in path order.

    The scan is the one structure facts use. Test files are left out unless *include_tests* is set, so no question
    is anchored in one, the guesser never sees one and their lines never count. Git-ignored files, `node_modules`,
    vendored folders, virtual environments and minified JS stay out. Node starts only when a JS or TS file is found. With
    no Node those files are left out with one warning, sent to *warn* or else to stderr.
    """
    texts = {}
    for path in source_paths(root, {"include_tests": include_tests, "exclude": ()}):
        text = readable_text(path) if is_js(path) else _python_text(path)
        if text is not None:
            texts[path.relative_to(root).as_posix()] = text
    scripts = _script_facts(root, {path: text for path, text in texts.items() if is_js(path)}, warn)
    return [_source_file(path, text, scripts) for path, text in texts.items() if not is_js(path) or path in scripts]


def _python_text(path: Path) -> str | None:
    """Return a Python file's text, or None when it is not UTF-8."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _script_facts(root: Path, texts: dict[str, str], warn: Callable[[str], None] | None) -> dict[str, dict]:
    """Read the JS and TS files through the helper. A helper that fails stops the score."""
    if not texts:
        return {}
    try:
        facts = js_score_facts(root, texts, warn or _to_stderr)
    except HelperError as error:
        raise ScoreError(str(error)) from error
    return facts or {}


def _to_stderr(message: str) -> None:
    """Print a warning on stderr."""
    print(message, file=sys.stderr)


def _source_file(path: str, text: str, scripts: dict[str, dict]) -> SourceFile:
    """Build one source file from its text, using the helper's facts for JS and TS."""
    lines = physical_line_count(text)
    if path not in scripts:
        return SourceFile(path, lines, _purpose(text), tuple(_definitions(text)), text)
    facts = scripts[path]
    return SourceFile(path, lines, facts["purpose"] or NO_PURPOSE, facts["definitions"], text, facts["outline"],
                      facts["places"])


def _purpose(text: str) -> str:
    """Return a Python module's one-line purpose without exposing its code to the guesser."""
    try:
        value = ast.get_docstring(ast.parse(text), clean=False)
    except SyntaxError:
        value = None
    if value:
        return value.strip().splitlines()[0]
    for line in text.splitlines()[:5]:
        match = re.match(r"\s*(?://|/\*|\*)\s*(.+?)\s*(?:\*/)?$", line)
        if match:
            return match.group(1)
    return NO_PURPOSE


def _definitions(text: str) -> Iterable[str]:
    """Find the top-level Python names that a question must not disclose."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return ()
    names = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            names.extend(_assigned_names(node))
    return names


def _assigned_names(node: ast.Assign | ast.AnnAssign) -> Iterable[str]:
    """Extract simple top-level Python assignment names."""
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    return [target.id for target in targets if isinstance(target, ast.Name)]
