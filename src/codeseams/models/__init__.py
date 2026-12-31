"""Load model providers and check JSON model answers."""

from __future__ import annotations

from typing import Any

from codeseams.model_rules import runtime

from .answer_check import Check, checked_answer, retry_message
from .anthropic_api import Anthropic
from .api import (
    DEFAULT_TIMEOUT_SECONDS,
    Message,
    MissingKey,
    Model,
    ModelError,
    ModelTimeout,
    ThreadUsage,
    UnusableAnswer,
    Usage,
)
from .command import Command
from .gemini_api import Gemini
from .ollama import Ollama
from .openai_compatible import OpenAICompatible
from .recorded import Recorded
from .registry import BUILT_IN_POINTS, canonical_name, provider


def load(config: dict[str, Any]) -> Model:
    """Construct a built-in or `seams.models` entry-point provider."""
    try:
        provider_name = config["provider"]
    except KeyError as error:
        raise ModelError("model configuration needs provider") from error
    provider_name = canonical_name(provider_name)
    options = {key: value for key, value in config.items() if key != "provider"}
    if "timeout_seconds" in options:
        options["timeout"] = options.pop("timeout_seconds")
    if provider_name == "recorded":
        options = _recorded_options(options)
    if runtime.frozen() and provider_name not in BUILT_IN_POINTS:
        raise ModelError(f"The model provider {provider_name!r} is not built in, so it would be a Python plugin. "
                         f"{runtime.PLUGIN_HINT}")
    try:
        return provider(provider_name).factory(**options)
    except (ImportError, TypeError, ValueError) as error:
        raise ModelError(str(error)) from error


def _recorded_options(options: dict[str, Any]) -> dict[str, Any]:
    """Turn an optional nested recording provider configuration into a model."""
    nested = options.pop("record_provider", None)
    if nested is None:
        return options
    if not isinstance(nested, dict):
        raise ModelError("record_provider must be a model configuration table")
    options["provider"] = load(nested)
    return options


def ask_json(
    model: Model, messages: list[Message], *, schema: dict[str, Any] | None = None,
    max_tokens: int = 1024, temperature: float = 0, attempts: int = 2,
    expect: dict[str, Any] | None = None, check: Check | None = None,
) -> dict[str, Any]:
    """Return the answer's JSON object once it passes every check, asking again with the error, at most *attempts* calls.

    The checks are that the answer is not empty, holds a JSON object, matches *expect* (a small JSON schema, or
    *schema* when *expect* is not given) and passes *check*, which returns an error or None. The retry repeats the
    original messages and adds the exact check error. A timeout or provider error is never retried, it is raised.
    An answer that fails every time raises UnusableAnswer with the last error.
    """
    request = messages
    error = ""
    for _ in range(attempts):
        answer = model.complete(request, schema=schema, max_tokens=max_tokens, temperature=temperature)
        value, error = checked_answer(answer, expect if expect is not None else schema, check)
        if value is not None:
            return value
        request = messages + [{"role": "user", "content": retry_message(error)}]
    raise UnusableAnswer(error, attempts)


__all__ = [
    "DEFAULT_TIMEOUT_SECONDS", "Anthropic", "Command", "Gemini", "Message", "MissingKey", "Model", "ModelError",
    "ModelTimeout", "Ollama", "OpenAICompatible", "Recorded", "ThreadUsage", "UnusableAnswer", "Usage", "ask_json", "load",
]
