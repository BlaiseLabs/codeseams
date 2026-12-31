"""Remember in .seams/models.json which model configs ranked the sample layouts the wrong way."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from codeseams.model_rules.key_guard import scrub
from codeseams.model_rules.model_names import label

MARKS_FILE = Path(".seams") / "models.json"
VERSION = 1
# How long a call may take changes nothing about how well a model guesses, so these keys stay out of the identity.
NOT_IDENTITY = frozenset({"timeout", "timeout_seconds"})


def config_key(config: Mapping[str, Any], purpose_lines: bool) -> str:
    """Return a short digest naming one model config: every key of its model table, and purpose_lines.

    The table holds the provider, the model, the base URL and the name of the key variable, never a key itself.
    """
    table = {key: value for key, value in config.items() if key not in NOT_IDENTITY}
    identity = json.dumps({"model": table, "purpose_lines": bool(purpose_lines)}, sort_keys=True, default=str)
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def model_label(config: Mapping[str, Any]) -> str:
    """Name a model config the way people write it, such as ollama/gemma3:4b, with no URL, path or key."""
    return label(config)


def is_unreliable(root: Path, config: Mapping[str, Any], purpose_lines: bool) -> bool:
    """Say whether the last finished test of this model config ranked the layouts the wrong way.

    A config that was never tested, or whose last test passed, is not marked.
    """
    if not config:
        return False
    return config_key(config, purpose_lines) in _read(root)


def record(root: Path, config: Mapping[str, Any], purpose_lines: bool, entry: dict[str, Any] | None) -> bool:
    """Store the mark for a wrong ranking (*entry*), or clear it after a right one (None).

    Return whether a mark was there before. The file is written only when it changes.
    """
    marks = _read(root)
    key = config_key(config, purpose_lines)
    had = key in marks
    if entry is None and not had:
        return had
    if entry is None:
        del marks[key]
    else:
        marks[key] = {"model": model_label(config), "purpose_lines": bool(purpose_lines), **entry}
    path = root / MARKS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(scrub(json.dumps({"version": VERSION, "unreliable": marks}, indent=2, sort_keys=True)) + "\n",
                    encoding="utf-8")
    return had


def _read(root: Path) -> dict[str, Any]:
    """Return the stored marks by config key, or none when the file is missing or not one Seams wrote."""
    try:
        saved = json.loads((root / MARKS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(saved, dict) or saved.get("version") != VERSION or not isinstance(saved.get("unreliable"), dict):
        return {}
    return dict(saved["unreliable"])
