"""Check the model tables before any model call, naming the table and key of each mistake."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from importlib.metadata import entry_points
from typing import Any

from codeseams.model_rules import runtime

GROUPS = ("plan", "guess")


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _positive(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _words(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(item, str) for item in value)


def _table(value: Any) -> bool:
    return isinstance(value, Mapping)


# Each key a built-in provider takes, with its check and the words a mistake shows.
KEY_TYPES: dict[str, tuple[Callable[[Any], bool], str]] = {
    "provider": (_text, "a provider name in quotes"),
    "model": (_text, "a model name in quotes"),
    "base_url": (_text, "an address in quotes"),
    "api_key_env": (_text, "the name of an environment variable in quotes"),
    "timeout": (_positive, "a number of seconds above 0"),
    "timeout_seconds": (_positive, "a number of seconds above 0"),
    "num_ctx": (_whole, "a whole number above 0"),
    "context_limit": (_whole, "a whole number above 0"),
    "argv": (_words, "a list of strings, such as [\"my-model\", \"--json\"]"),
    "path": (_text, "a file path in quotes"),
    "record_provider": (_table, "a table"),
}
_TIMED = {"provider", "timeout", "timeout_seconds"}
PROVIDER_KEYS = {
    "openai_compatible": (_TIMED | {"base_url", "model", "api_key_env"}, ("base_url", "model")),
    "ollama": (_TIMED | {"model", "base_url", "num_ctx", "context_limit"}, ("model",)),
    "anthropic": (_TIMED | {"model", "api_key_env", "base_url"}, ("model",)),
    "gemini": (_TIMED | {"model", "api_key_env", "base_url"}, ("model",)),
    "command": (_TIMED | {"argv"}, ("argv",)),
    "recorded": ({"provider", "path", "record_provider"}, ("path",)),
}
PROVIDER_KEYS["openai-compatible"] = PROVIDER_KEYS["openai_compatible"]


def check_model_tables(model: Mapping[str, Any], prefix: str) -> None:
    """Check the base table and both group tables as each group will use them. *prefix* names the base table.

    Every table is checked on every command, so a mistake in the plan table never waits for a planning call.
    Raises ValueError with the table and key of the first mistake. No provider is imported.
    """
    base = {key: value for key, value in model.items() if key not in GROUPS}
    _check_table(prefix, base)
    for group in GROUPS:
        override = model.get(group, {})
        _check_table(f"{prefix}.{group}", override)

        def origin(key: str, group: str = group, override: Mapping[str, Any] = override) -> str:
            return f"[{prefix}.{group}]" if key in override else f"[{prefix}]"

        missing = endpoint_keys_to_set(base, override)
        if missing:
            raise ValueError(f"[{prefix}.{group}] changes provider and must set {', '.join(missing)}, so its calls "
                             f"never go to the address or key of [{prefix}].")
        _check_resolved(merge(base, override), origin, group)


ENDPOINT_KEYS = ("api_key_env", "base_url")
TIMEOUT_KEYS = ("timeout_seconds", "timeout")  # two names for one setting, so a group table's own one wins


def _takes(provider: Any, key: str) -> bool:
    """Say whether a provider takes a key. A plugin provider is taken to take any key."""
    return provider not in PROVIDER_KEYS or key in PROVIDER_KEYS[provider][0]


def endpoint_keys_to_set(base: Mapping[str, Any], override: Mapping[str, Any]) -> list[str]:
    """Name the address and key settings a group table that changes provider must set itself.

    They are the ones the base table sets and the group's provider takes. Inheriting them would send the group's
    calls, and the code in them, to a place chosen for another provider.
    """
    provider = override.get("provider")
    if provider is None or provider == base.get("provider"):
        return []
    return [key for key in ENDPOINT_KEYS if key in base and key not in override and _takes(provider, key)]


def merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Return a group's table. A group that changes provider keeps no address, key or setting its provider lacks."""
    if any(key in override for key in TIMEOUT_KEYS):
        base = {key: value for key, value in base.items() if key not in TIMEOUT_KEYS}
    provider = override.get("provider")
    if provider is None or provider == base.get("provider"):
        return {**base, **override}
    kept = {key: value for key, value in base.items() if key not in ENDPOINT_KEYS and _takes(provider, key)}
    return {**kept, **override}


def _check_resolved(resolved: Mapping[str, Any], origin: Callable[[str], str], group: str) -> None:
    """Check one group's merged table. *origin* names the table each key came from."""
    provider = resolved.get("provider")
    if provider is None:
        raise ValueError(f"{origin('provider')} provider is missing. The {group} calls need one, such as "
                         "provider = \"ollama\".")
    _check_installed(provider, origin("provider"))
    if provider not in PROVIDER_KEYS:
        return  # A plugin provider owns its keys.
    known, required = PROVIDER_KEYS[provider]
    for key in resolved:
        if key not in known:
            raise ValueError(f"{origin(key)} {key} is not a setting of the {provider} provider, which takes "
                             f"{', '.join(sorted(known))}.")
    for key in required:
        if key not in resolved:
            raise ValueError(f"{origin('provider')} {key} is missing. The {provider} provider needs it for the "
                             f"{group} calls.")
    if provider == "recorded" and "record_provider" in resolved:
        table = f"{origin('record_provider')[1:-1]}.record_provider"
        nested = resolved["record_provider"]
        for key, value in nested.items():
            _check_type(table, key, value)
        _check_resolved(nested, lambda _key: f"[{table}]", group)


def _check_table(table: str, values: Mapping[str, Any]) -> None:
    """Check the kind of each known key in one table, and that it sets the timeout only once."""
    for key, value in values.items():
        _check_type(table, key, value)
    if all(key in values for key in TIMEOUT_KEYS):
        raise ValueError(f"[{table}] sets both timeout and timeout_seconds. Keep only timeout_seconds.")


def _check_type(table: str, key: str, value: Any) -> None:
    """Refuse a known key with a value of the wrong kind. A key no built-in knows is left to the provider check."""
    rule = KEY_TYPES.get(key)
    if rule is not None and not rule[0](value):
        raise ValueError(f"[{table}] {key} must be {rule[1]}.")


def _check_installed(provider: str, table: str) -> None:
    """Refuse a provider that is neither built in nor installed as a seams.models plugin. Nothing is imported."""
    if provider in PROVIDER_KEYS:
        return
    if runtime.frozen():
        raise ValueError(f"{table} provider {provider!r} is not built in, so it would be a Python plugin. "
                         f"{runtime.PLUGIN_HINT}")
    if not any(point.name == provider for point in entry_points(group="seams.models")):
        raise ValueError(f"{table} provider {provider!r} is not installed. Built in are "
                         f"{', '.join(sorted(name for name in PROVIDER_KEYS if '-' not in name))}.")
