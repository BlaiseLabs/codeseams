"""Hide every model key from what Seams prints, logs or saves, replacing it in full with one fixed placeholder."""

from __future__ import annotations

import base64
import os
import re
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import quote, quote_plus

# The placeholder never depends on the key. It shows no key character, no length and no prefix.
PLACEHOLDER = "[key hidden]"
# Any run of this many characters from a key counts as part of the key and is hidden.
SHORTEST_PIECE = 8
# Header names that carry a key. Their values are replaced in full before they reach a log.
KEY_HEADERS = frozenset({"authorization", "proxy-authorization", "x-api-key", "x-goog-api-key", "api-key"})
# Variables a built-in provider reads when no api_key_env is set.
DEFAULT_KEY_VARIABLES = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY")
# Fields whose value is a key in any table Seams echoes. api_key_env holds only a variable name.
KEY_FIELD_WORDS = ("key", "token", "secret", "password")
_LOOKS_LIKE_KEY = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:sk-|ghp_|xai-|AIza|bearer\s+)[A-Za-z0-9_+\-/=%&.]{8,}"
)
_HEADER_PREFIXES = ("Bearer ", "Authorization: Bearer ", "x-api-key: ", "x-goog-api-key: ")

_keys: set[str] = set()
_forms: list[str] = []


def remember(key: str | None) -> None:
    """Hide this key, and every form of it, from all later output of the run."""
    if not key or len(key) < SHORTEST_PIECE or key in _keys:
        return
    _keys.add(key)
    _forms.extend(form for form in _encoded_forms(key) if form not in _forms)
    _forms.sort(key=len, reverse=True)


def remember_variables(names: Iterable[str]) -> None:
    """Hide the value of each named environment variable that is set."""
    for name in names:
        remember(os.environ.get(name))


def forget_all() -> None:
    """Drop every remembered key. Tests use it to start clean."""
    _keys.clear()
    _forms.clear()


def _encoded_forms(key: str) -> list[str]:
    """Return the URL-encoded and base64 forms of a key, as a header dump or a URL would show it."""
    forms = {quote(key, safe=""), quote_plus(key), quote(key)}
    for prefix in ("", *_HEADER_PREFIXES):
        payload = (prefix + key).encode("utf-8")
        for offset in range(3):
            forms.update(_stable_base64(payload, offset))
    return sorted(form for form in forms if form != key and len(form) >= SHORTEST_PIECE)


def _stable_base64(payload: bytes, offset: int) -> list[str]:
    """Return the base64 letters that encode only *payload* when it starts *offset* bytes into a longer text."""
    standard = base64.b64encode(b"\0" * offset + payload).decode("ascii")
    start, end = 4 * -(-offset // 3), 4 * ((offset + len(payload)) // 3)
    middle = standard[start:end]
    return [middle, middle.replace("+", "-").replace("/", "_")]


def scrub(text: str) -> str:
    """Replace every remembered key, any 8 characters in a row of one, and its encoded forms, with the placeholder."""
    if not _keys or not text:
        return text
    for form in _forms:
        text = text.replace(form, PLACEHOLDER)
    for key in sorted(_keys, key=len, reverse=True):
        text = _hide_pieces(text, key)
    return text


def _hide_pieces(text: str, key: str) -> str:
    """Hide each run of at least SHORTEST_PIECE characters copied from *key*, however long the run."""
    starts: dict[str, list[int]] = {}
    for index in range(len(key) - SHORTEST_PIECE + 1):
        starts.setdefault(key[index:index + SHORTEST_PIECE], []).append(index)
    finder = re.compile("|".join(re.escape(piece) for piece in starts))
    parts, position = [], 0
    while (found := finder.search(text, position)) is not None:
        length = max(_run_length(text, found.start(), key, start) for start in starts[found.group()])
        parts += [text[position:found.start()], PLACEHOLDER]
        position = found.start() + length
    return "".join(parts) + text[position:]


def _run_length(text: str, at: int, key: str, start: int) -> int:
    """Count how many characters of *text* from *at* match *key* from *start*."""
    length = 0
    while at + length < len(text) and start + length < len(key) and text[at + length] == key[start + length]:
        length += 1
    return length


def hide_key_shapes(text: str) -> str:
    """Hide text that looks like a key, for messages about settings files whose keys Seams never read."""
    return _LOOKS_LIKE_KEY.sub(PLACEHOLDER, scrub(text))


def mask_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Return request headers for a log, with every key header replaced in full by the placeholder."""
    return {name: PLACEHOLDER if name.lower() in KEY_HEADERS else scrub(str(value)) for name, value in headers.items()}


def mask_config(value: Any, field: str = "") -> Any:
    """Return a settings table for a log, with every key field and key-shaped text replaced in full."""
    if isinstance(value, Mapping):
        return {name: mask_config(item, str(name)) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_config(item, field) for item in value]
    name = field.lower().replace("-", "_")
    if name != "api_key_env" and any(word in name for word in KEY_FIELD_WORDS):
        return PLACEHOLDER
    if isinstance(value, str):
        return hide_key_shapes(value)
    return value


def key_variables(settings: Any) -> list[str]:
    """Name every variable a model table or preset in *settings* reads its key from, and the providers' defaults."""
    names = list(DEFAULT_KEY_VARIABLES)
    tables: list[Any] = [settings.get("model"), *(settings.get("providers") or {}).values()]
    while tables:
        table = tables.pop()
        if not isinstance(table, Mapping):
            continue
        if isinstance(table.get("api_key_env"), str):
            names.append(table["api_key_env"])
        tables.extend(item for item in table.values() if isinstance(item, Mapping))
    return names


class HiddenKeys:
    """A text stream that hides every remembered key before it writes."""

    def __init__(self, stream: Any) -> None:
        self.stream = stream

    def write(self, text: str) -> int:
        """Write the text with keys hidden, and report the length written as the caller passed it."""
        self.stream.write(scrub(text))
        return len(text)

    def flush(self) -> None:
        """Flush the stream underneath."""
        self.stream.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.stream, name)
