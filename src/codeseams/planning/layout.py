"""Show today's file tree and the planned module tree side by side in 120 columns."""

from __future__ import annotations

import textwrap
from pathlib import Path
from typing import Any

from codeseams.planning.plan import definitions_in
from codeseams.source_files import physical_line_count as _physical_line_count
from codeseams.source_files import source_paths as _source_paths

WIDTH = 120
_GAP = " | "
_LEFT = (WIDTH - len(_GAP)) // 2
_RIGHT = WIDTH - len(_GAP) - _LEFT
_INDENT = "  "
NOTE = "Planned counts add up the definitions in each module, so imports and blank lines between them are left out."


def layout(root: Path, settings: object, plan: dict[str, Any]) -> dict[str, Any]:
    """Return the before and after trees with physical line counts.

    A file counts every physical line, blanks and comments included, as the score does. A planned module
    counts the lines of the definitions placed in it, so imports and spacing between definitions are left out.
    """
    files = []
    for path in _source_paths(root, settings):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        files.append({"path": path.relative_to(root).as_posix(), "lines": _physical_line_count(text)})
    files.sort(key=lambda item: item["path"].rpartition("/")[::2])
    sizes = {item.identifier: item.lines for item in definitions_in(root, settings)}
    modules = [
        {"name": module["name"], "purpose": module["purpose"],
         "lines": sum(sizes.get(member, 0) for member in module["members"])}
        for module in plan["module"]
    ]
    return {
        "before": {"lines": sum(item["lines"] for item in files), "files": files},
        "after": {"lines": sum(item["lines"] for item in modules), "modules": modules},
    }


def render(trees: dict[str, Any]) -> list[str]:
    """Return printable lines with today's files on the left and planned modules on the right."""
    before, after = trees["before"], trees["after"]
    left = [_fit(f"Today. {_count(before['lines'])} in {_plural(len(before['files']), 'file')}", _LEFT)]
    right = [_fit(f"Planned. {_count(after['lines'])} in {_plural(len(after['modules']), 'module')}", _RIGHT)]
    left.append("-" * _LEFT)
    right.append("-" * _RIGHT)
    left.extend(_file_rows(before["files"]))
    right.extend(_module_rows(after["modules"]))
    rows = max(len(left), len(right))
    left += [""] * (rows - len(left))
    right += [""] * (rows - len(right))
    lines = [f"{one:<{_LEFT}}{_GAP}{two}".rstrip() for one, two in zip(left, right)]
    return lines + [NOTE]


def _file_rows(files: list[dict[str, Any]]) -> list[str]:
    """List files under a header for each directory, each with its line count."""
    rows, directory = [], None
    for item in files:
        parent, _, name = item["path"].rpartition("/")
        if parent != directory and parent:
            rows.append(_fit(parent + "/", _LEFT))
        directory = parent
        indent = _INDENT if parent else ""
        rows.append(_counted(indent + name, item["lines"], _LEFT))
    return rows


def _module_rows(modules: list[dict[str, Any]]) -> list[str]:
    """List each module with its line count, then its purpose wrapped below it."""
    rows = []
    for module in modules:
        rows.append(_counted(module["name"], module["lines"], _RIGHT))
        purpose = module["purpose"] or "(no purpose yet)"
        rows.extend(textwrap.wrap(purpose, _RIGHT, initial_indent=_INDENT, subsequent_indent=_INDENT))
    return rows


def _counted(text: str, lines: int, width: int) -> str:
    """Put a line count at the right edge, shortening the text so the count always shows."""
    count = f"{lines:,}"
    room = width - len(count) - 1
    return f"{_fit(text, room):<{room}} {count}"


def _fit(text: str, width: int) -> str:
    """Shorten text to width, marking the cut with an ellipsis."""
    return text if len(text) <= width else text[:width - 1] + "…"


def _count(lines: int) -> str:
    """Say a line total in words."""
    return _plural(lines, "line")


def _plural(number: int, word: str) -> str:
    """Join a number and a word, adding s when needed."""
    return f"{number:,} {word}{'' if number == 1 else 's'}"
