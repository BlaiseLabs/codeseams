"""Define the small, vendor-free model interface."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Protocol, TypedDict

PROVIDER_API_VERSION = 1
DEFAULT_TIMEOUT_SECONDS = 120  # for each model call, set by timeout_seconds in the model table
SCHEMA_SUPPORT_VALUES = frozenset({"schema", "json", "none"})


class Message(TypedDict):
    """One chat message sent to a model."""

    role: str
    content: str


@dataclass(frozen=True)
class Usage:
    """Token counts reported for one model request."""

    input_tokens: int | None = None
    output_tokens: int | None = None


class ThreadUsage:
    """Keep a provider's last_usage apart per thread, so calls running at once never read each other's tokens.

    A provider that says concurrent_calls = True sets last_usage after each request as usual. With this
    descriptor on the class, the value it sets is the one the same thread reads back.
    """

    def __get__(self, owner_object: Any, owner: type | None = None) -> Any:
        if owner_object is None:
            return self
        return getattr(_slot(owner_object), "value", Usage())

    def __set__(self, owner_object: Any, value: Usage) -> None:
        _slot(owner_object).value = value


def _slot(owner_object: Any) -> threading.local:
    """Return the object's per-thread store, made once. dict.setdefault is atomic, so two threads share one."""
    return owner_object.__dict__.setdefault("_thread_usage", threading.local())


class ModelError(Exception):
    """A model rejected a request or could not provide an answer."""


class MissingKey(ModelError):
    """The environment variable named in api_key_env is not set. Every caller stops at the first call."""


class ModelTimeout(ModelError):
    """A model request exceeded its configured timeout."""


class UnusableAnswer(ModelError):
    """The model answered every call, but no answer passed the check. *error* is the last check error."""

    def __init__(self, error: str, calls: int) -> None:
        super().__init__(f"No usable answer after {calls} {'call' if calls == 1 else 'calls'}. {error}")
        self.error, self.calls = error, calls


def validate_provider_declarations(name: str, factory: Any) -> None:
    """Require every provider factory to state its output and context support."""
    schema_support = getattr(factory, "schema_support", None)
    if schema_support not in SCHEMA_SUPPORT_VALUES:
        raise ValueError(
            f"provider {name!r} must declare schema_support as schema, json, or none"
        )
    context_tokens = getattr(factory, "context_tokens", None)
    if (not isinstance(context_tokens, int) or isinstance(context_tokens, bool)
            or context_tokens < 1):
        raise ValueError(f"provider {name!r} must declare context_tokens as a positive whole number")


class Model(Protocol):
    """The only interface the Seams core needs from a model.

    A provider may also have a digest() method returning the digest of the model's weights, or None, as Ollama
    does. Seams records it in the baseline and a different digest counts as a different model.

    A provider that can take several requests at once says concurrent_calls = True and keeps last_usage per
    thread, for example with ThreadUsage. Without it Seams sends that provider one request at a time.
    """

    name: str
    last_usage: Usage

    def complete(
        self,
        messages: list[Message],
        *,
        schema: dict[str, Any] | None = None,
        max_tokens: int = 1024,
        temperature: float = 0,
    ) -> str:
        """Return one answer and set usage for this request."""


def validate_request(
    messages: list[Message], schema: dict[str, Any] | None, max_tokens: int, temperature: float
) -> None:
    """Reject malformed requests before a provider sends them."""
    if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or max_tokens < 1:
        raise ValueError("max_tokens must be a positive whole number")
    if not isinstance(temperature, (int, float)) or isinstance(temperature, bool) or not 0 <= temperature <= 2:
        raise ValueError("temperature must be a number from 0 to 2")
    if schema is not None and not isinstance(schema, dict):
        raise ValueError("schema must be a JSON Schema object or None")
    for message in messages:
        if not isinstance(message, dict) or set(message) != {"role", "content"}:
            raise ValueError("each message must have role and content")
        if message["role"] not in {"system", "user", "assistant"} or not isinstance(message["content"], str):
            raise ValueError("message role or content is invalid")
