"""Read JavaScript and TypeScript files for the guessing score through the Node helper, starting Node once a run."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from codeseams.js_files.js_helper import NodeMissing, run_helper
from codeseams.package_map.purpose import purpose_comment

# Answers already read, keyed by project, path and text, so the plan's second look at the same files reuses them.
_READ: dict[tuple[str, str, str], dict[str, Any] | None] = {}


def js_score_facts(root: Path, texts: dict[str, str], warn: Callable[[str], None]) -> dict[str, dict[str, Any]] | None:
    """Return the purpose line, defined names and outline lines of each JS or TS file, by relative path.

    Node starts once for the files not read before, and never when there are none. A file the parser rejects maps
    to empty facts, as an unparsable Python file does. With no Node the files are left out with one warning, and
    the answer is None. A helper that fails raises HelperError.
    """
    keys = {path: (str(root), path, hashlib.sha256(text.encode()).hexdigest()) for path, text in texts.items()}
    unread = [{"path": path, "text": texts[path]} for path, key in keys.items() if key not in _READ]
    if unread:
        try:
            answer = run_helper("score", {"files": unread})
        except NodeMissing as error:
            warn(f"Left out {len(texts)} JavaScript or TypeScript files. {error}")
            return None
        for item in answer["files"]:
            _READ[keys[item["path"]]] = None if "error" in item else _facts(item)
    return {path: _READ[key] or _EMPTY for path, key in keys.items()}


_EMPTY: dict[str, Any] = {"purpose": None, "definitions": (), "outline": (), "places": ()}


def _facts(item: dict[str, Any]) -> dict[str, Any]:
    """Keep what the score needs from the helper's answer for one file."""
    return {
        "purpose": purpose_comment(item["comments"]) or None,
        "definitions": tuple(item["definitions"]),
        "outline": tuple(item["outline"]),
        "places": tuple(item["places"].items()),
    }
