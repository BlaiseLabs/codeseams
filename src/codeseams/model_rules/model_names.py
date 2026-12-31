"""Name the models behind a score by provider and model only, and read them back from saved results."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from codeseams.model_rules.key_guard import scrub

UNKNOWN = "unknown"
# A step is the call group the model served. plan writes questions, plans and names modules. guess picks files.
STEPS = ("plan", "guess")
_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
_SEPARATORS = re.compile(r"[\\/]+")


def safe_name(text: object) -> str:
    """Return a provider or model name with no base URL, file path or key in it.

    A name with a scheme, an absolute path, a home folder or a drive letter keeps only its last part, so
    /home/me/models/q4.gguf becomes q4.gguf. A model id such as hf.co/org/model:tag stays as it is.
    """
    name = scrub(str(text if text is not None else "")).strip()
    if _looks_like_place(name):
        name = _SEPARATORS.split(name.rstrip("\\/"))[-1]
    return name or UNKNOWN


def _looks_like_place(name: str) -> bool:
    """Say whether a name is a URL or a file path rather than a model id."""
    if name.startswith(("/", "\\", "~", "./", "../", ".\\")) or _DRIVE.match(name):
        return True
    home = str(Path.home())
    return ":/" in name or ":\\" in name or (len(home) > 1 and home in name)


def entry(step: str, config: Mapping[str, Any], fallback: str = UNKNOWN) -> dict[str, str]:
    """Name the model one step used, from its model table, by provider and model name only.

    The name is the table's model, or for a command model the program's file name, or else *fallback*.
    """
    name = config.get("model")
    if not name and isinstance(config.get("argv"), list) and config["argv"]:
        name = Path(str(config["argv"][0])).name
    return {"provider": safe_name(config.get("provider", UNKNOWN)), "name": safe_name(name or fallback),
            "step": step}


def label(config: Mapping[str, Any]) -> str:
    """Name a model table the way people write it, such as ollama/gemma3:4b, with no URL, path or key."""
    item = entry("", config, "")
    return item["provider"] if item["name"] == UNKNOWN else f"{item['provider']}/{item['name']}"


def unknown(step: str) -> dict[str, str]:
    """Name a model an earlier run used but did not record."""
    return {"provider": UNKNOWN, "name": UNKNOWN, "step": step}


def read_back(saved: object, step: str) -> dict[str, str]:
    """Return the entry for *step* that a saved result recorded, or an unknown one. Never the configured model."""
    models = saved.get("models") if isinstance(saved, dict) else None
    for item in models if isinstance(models, list) else []:
        if isinstance(item, dict) and item.get("step") == step and _named(item):
            return {"provider": safe_name(item["provider"]), "name": safe_name(item["name"]), "step": step}
    return unknown(step)


def _named(item: Mapping[str, Any]) -> bool:
    """Say whether a saved entry has a non-empty provider and name."""
    return all(isinstance(item.get(key), str) and item[key].strip() for key in ("provider", "name"))


def lines(models: list[Mapping[str, Any]]) -> list[str]:
    """Say one line per step, such as Model ollama/gemma3:4b (guess), or Model none for a result with no model."""
    if not models:
        return ["Model none"]
    return [_line(item) for item in models]


def _line(item: Mapping[str, Any]) -> str:
    """Say one model line. A model an earlier run did not record shows as unknown."""
    if item.get("provider") == UNKNOWN and item.get("name") == UNKNOWN:
        return f"Model unknown ({item['step']})"
    return f"Model {item['provider']}/{item['name']} ({item['step']})"
