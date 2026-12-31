"""Post JSON to a model server with the standard library and name the failure."""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any

from codeseams.model_rules import key_guard

from .api import Message, MissingKey, ModelError, ModelTimeout

LOG = logging.getLogger("codeseams.models")


def post_json(url: str, body: dict[str, Any], headers: dict[str, str], timeout: float, label: str) -> Any:
    """Send one POST and decode its JSON answer, raising a model error that never holds a header.

    The log shows the address and the headers with each key header replaced in full. Every key is hidden from the
    answer before anything reads it, so a server that echoes the key back cannot put it in a report or a cache.
    """
    sent = {"Content-Type": "application/json", **headers}
    LOG.debug("POST %s with headers %s", url, key_guard.mask_headers(sent))
    request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=sent, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = key_guard.scrub(response.read().decode("utf-8", errors="replace"))
            LOG.debug("%s answered %s with %d characters", url, response.status, len(text))
            return json.loads(text)
    except TimeoutError as error:
        LOG.debug("%s did not answer within %s seconds", url, timeout)
        raise ModelTimeout(f"model request timed out after {timeout:g} seconds") from error
    except urllib.error.HTTPError as error:
        LOG.debug("%s answered %s: %s", url, error.code, key_guard.scrub(_body(error)))
        raise ModelError(f"{label} model request failed with HTTP {error.code}") from error
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as error:
        if isinstance(getattr(error, "reason", None), TimeoutError):
            raise ModelTimeout(f"model request timed out after {timeout:g} seconds") from error
        LOG.debug("%s request failed", url, exc_info=True)
        raise ModelError(f"{label} model request failed") from error


def _body(error: urllib.error.HTTPError) -> str:
    """Read the start of an error answer for the log."""
    try:
        return error.read(2000).decode("utf-8", errors="replace")
    except OSError:
        return ""


def key_from(variable: str | None) -> str:
    """Read a key from the named environment variable, or return nothing when no variable is named."""
    if not variable:
        return ""
    key = os.environ.get(variable)
    if not key:
        raise MissingKey(f"The environment variable {variable} named in api_key_env is not set. Set it to the "
                         "model key and run again")
    key_guard.remember(key)
    return key


def split_system(messages: list[Message]) -> tuple[str, list[tuple[str, str]]]:
    """Pull system text out and join neighbouring messages that share a role, as Anthropic and Gemini want."""
    system = "\n\n".join(message["content"] for message in messages if message["role"] == "system")
    turns: list[tuple[str, str]] = []
    for message in messages:
        if message["role"] == "system":
            continue
        if turns and turns[-1][0] == message["role"]:
            turns[-1] = (message["role"], turns[-1][1] + "\n\n" + message["content"])
        else:
            turns.append((message["role"], message["content"]))
    return system, turns


def count(value: Any) -> int | None:
    """Keep a valid token count and mark anything else unknown."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None
