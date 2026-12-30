"""Find a model server already running on this machine, so a first run needs no settings."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

# Probed in this order, one after the other. Only the loopback address is ever asked, so no name is looked up.
OLLAMA_URL = "http://127.0.0.1:11434"
LM_STUDIO_URL = "http://127.0.0.1:1234"
PROBE_SECONDS = 2.0
# One sentence, printed once, at the very end of a run that found no model.
NO_MODEL_HINT = ("No model was found, so for a score set one in [tool.seams.model] or start Ollama (localhost:11434) "
                 "or LM Studio (localhost:1234) with a model.")


@dataclass(frozen=True)
class LocalModel:
    """A model a local server offered, as a model table and the words that name it."""

    config: dict[str, Any]
    label: str


def find_local_model(
    ollama_url: str = OLLAMA_URL, lm_studio_url: str = LM_STUDIO_URL, timeout: float = PROBE_SECONDS,
) -> LocalModel | None:
    """Ask Ollama and then LM Studio for their model lists and use the first chat model one offers.

    A server counts as found when its list answers within *timeout* seconds and names a model that is not only for
    embeddings. Ollama wins when both answer. Nothing else is contacted.
    """
    probes: tuple[tuple[str, Callable[[str, float], LocalModel | None]], ...] = (
        (ollama_url, _ollama), (lm_studio_url, _lm_studio))
    for url, probe in probes:
        found = probe(url.rstrip("/"), timeout)
        if found is not None:
            return found
    return None


def _ollama(url: str, timeout: float) -> LocalModel | None:
    """Return the first chat model Ollama lists at `GET /api/tags`."""
    listing = _get_json(f"{url}/api/tags", timeout)
    names = [item.get("name") or item.get("model") for item in _items(listing, "models")]
    name = _first_chat_model(names)
    if name is None:
        return None
    return LocalModel({"provider": "ollama", "base_url": url, "model": name},
                      f"Ollama at {_place(url)} with the model {name}")


def _lm_studio(url: str, timeout: float) -> LocalModel | None:
    """Return the first chat model LM Studio lists at `GET /v1/models`."""
    listing = _get_json(f"{url}/v1/models", timeout)
    name = _first_chat_model([item.get("id") for item in _items(listing, "data")])
    if name is None:
        return None
    return LocalModel({"provider": "openai_compatible", "base_url": f"{url}/v1", "model": name},
                      f"LM Studio at {_place(url)} with the model {name}")


def _get_json(url: str, timeout: float) -> Any:
    """Fetch one JSON document straight from the server, never through a proxy. Return None when that fails."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as response:
            return json.load(response)
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _items(listing: Any, key: str) -> list[dict[str, Any]]:
    """Return the entries of a model list, leaving out anything that is not a table."""
    entries = listing.get(key) if isinstance(listing, dict) else None
    return [item for item in entries if isinstance(item, dict)] if isinstance(entries, list) else []


def _first_chat_model(names: list[Any]) -> str | None:
    """Return the first model name that is not an embedding model, which cannot answer a question."""
    for name in names:
        if isinstance(name, str) and name and "embed" not in name.lower():
            return name
    return None


def _place(url: str) -> str:
    """Name a loopback server the way people write it, such as localhost:11434."""
    return "localhost:" + url.rpartition(":")[2]
