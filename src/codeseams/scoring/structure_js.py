"""Read JavaScript and TypeScript files into structure facts through the Node helper."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from codeseams.js_files.js_helper import NodeMissing, run_helper
from codeseams.package_map.purpose import comments_have_purpose
from codeseams.source_files import physical_line_count

MINIFIED_AVERAGE_LINE = 200


def js_file_facts(
    root: Path, paths: list[Path], warn: Callable[[str], None] | None = None
) -> list[dict[str, object]]:
    """Return one fact per readable JS or TS file, in the same form as the Python facts.

    Node starts once for all files, and never when the list is empty. Files that are not UTF-8, look minified or
    do not parse are left out, as unparsable Python files are. With no Node and a *warn* callback, the JS and TS
    files are left out with one warning, so a Python project with a few script files never needs Node.
    """
    texts = {}
    for path in paths:
        text = readable_text(path)
        if text is not None:
            texts[path.relative_to(root).as_posix()] = text
    if not texts:
        return []
    files = [{"path": relative, "text": text} for relative, text in texts.items()]
    try:
        answer = run_helper("structure", {"files": files})
    except NodeMissing as error:
        if warn is None:
            raise
        warn(f"Left out {len(files)} JavaScript or TypeScript files. {error}")
        return []
    return [_fact(item, texts[item["path"]]) for item in answer["files"] if "error" not in item]


def readable_text(path: Path) -> str | None:
    """Return a file's text, or None when it is not UTF-8 or looks minified."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    lines = physical_line_count(text)
    if lines and len(text) / lines > MINIFIED_AVERAGE_LINE:
        return None
    return text


def _fact(item: dict[str, object], text: str) -> dict[str, object]:
    """Turn the helper's answer for one file into a file fact."""
    return {
        "path": item["path"],
        "lines": physical_line_count(text),
        "code": item["code"],
        "has_purpose": comments_have_purpose(item["comments"]),
        "functions": item["functions"],
    }
