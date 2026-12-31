"""Refuse model keys written into settings files, so keys stay in environment variables."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

KEY_FIELDS = frozenset({"api_key", "key", "token"})
ENVIRONMENT_NAME = re.compile(r"^[A-Z_][A-Z0-9_]*$")
_SECRET_VALUE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:sk-|ghp_|xai-|AIza|api[_-]?key|bearer\s+)[A-Za-z0-9_+\-/=]{8,}"
)
_EXAMPLE = 'for example api_key_env = "ANTHROPIC_API_KEY", and set the key in that variable'


class KeyInSettings(ValueError):
    """A settings file holds a model key, or names its variable wrongly."""


def check_file_keys(configured: Mapping[str, Any], source: Path) -> None:
    """Check every model and provider table of one settings file, whether or not the file is used."""
    model, providers = configured.get("model"), configured.get("providers")
    prefix = "" if source.name == "seams.toml" else "tool.seams."
    if isinstance(model, Mapping):
        check_model_keys(model, f"[{prefix}model]", source)
        for group in ("plan", "guess"):
            if isinstance(model.get(group), Mapping):
                check_model_keys(model[group], f"[{prefix}model.{group}]", source)
    if isinstance(providers, Mapping):
        check_preset_keys(providers, f"{prefix}providers", source)


def check_preset_keys(presets: Mapping[str, Any], prefix: str, source: Path) -> None:
    """Check each provider preset table, which can carry api_key_env like a model table."""
    for name, preset in presets.items():
        if isinstance(preset, Mapping):
            check_model_keys(preset, f"[{prefix}.{name}]", source)


def check_model_keys(table: Mapping[str, Any], path: str, source: Path | None) -> None:
    """Refuse key fields and bad variable names in one table, never quoting a value."""
    location = str(source) if source is not None else "settings"
    for key, value in table.items():
        if key in {"plan", "guess"}:
            continue
        if key == "record_provider" and isinstance(value, Mapping):
            check_model_keys(value, f"{path[:-1]}.record_provider]", source)
        else:
            _check_option(str(key), value, path, location)


def _texts(value: Any) -> list[Any]:
    """Return a value as a list, so each word of a command list such as argv is checked as well."""
    return list(value) if isinstance(value, list) else [value]


def _check_option(key: str, value: Any, path: str, location: str) -> None:
    """Check one field of a model table."""
    if key.lower().replace("-", "_") in KEY_FIELDS:
        raise KeyInSettings(f"In {location}, {path} {key} would hold a model key in the file. Seams takes keys "
                            f"only from environment variables. Remove {key} and put the variable name in "
                            f"api_key_env, {_EXAMPLE}.")
    if key == "api_key_env":
        if not isinstance(value, str) or not ENVIRONMENT_NAME.fullmatch(value):
            raise KeyInSettings(f"In {location}, {path} api_key_env must be the name of an environment variable, "
                                f"in capitals, digits and underscores. Put the variable name there, {_EXAMPLE}.")
    elif any(isinstance(item, str) and _SECRET_VALUE.search(item) for item in _texts(value)):
        raise KeyInSettings(f"In {location}, {path} {key} looks like a model key. Put the key in an environment "
                            f"variable and its name in api_key_env, {_EXAMPLE}.")
