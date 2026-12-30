"""Talk to OpenAI-compatible chat-completion HTTP servers."""

from __future__ import annotations

from typing import Any

from .api import DEFAULT_TIMEOUT_SECONDS, Message, ModelError, ThreadUsage, Usage, validate_request
from .http import count, key_from, post_json


class OpenAICompatible:
    """POST chat requests without importing a vendor SDK."""

    schema_support = "schema"
    context_tokens = 128_000
    concurrent_calls = True
    last_usage = ThreadUsage()

    def __init__(
        self, base_url: str, model: str, api_key_env: str | None = None, timeout: float = DEFAULT_TIMEOUT_SECONDS, **_: Any
    ) -> None:
        self.base_url, self.model = base_url.rstrip("/"), model
        self.api_key_env, self.timeout = api_key_env, timeout
        self.name = f"openai_compatible:{model}"
        self.last_usage = Usage()

    def complete(
        self, messages: list[Message], *, schema: dict[str, Any] | None = None,
        max_tokens: int = 1024, temperature: float = 0,
    ) -> str:
        """Make exactly one HTTP request and return its content."""
        validate_request(messages, schema, max_tokens, temperature)
        key = self._key()
        body: dict[str, Any] = {
            "model": self.model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature,
        }
        if schema is not None:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        response = self._post("/chat/completions", body, headers)
        try:
            self.last_usage = _openai_usage(response.get("usage"))
            return _openai_text(response["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as error:
            raise ModelError("OpenAI-compatible response has no chat answer") from error

    def _key(self) -> str:
        return key_from(self.api_key_env)

    def _post(self, path: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        return post_json(self.base_url + path, body, headers, self.timeout, "OpenAI-compatible")


def _openai_usage(usage: Any) -> Usage:
    """Read optional token counts from an OpenAI-shaped response."""
    if not isinstance(usage, dict):
        return Usage()
    return Usage(_integer_or_none(usage.get("prompt_tokens")), _integer_or_none(usage.get("completion_tokens")))


def _openai_text(content: Any) -> str:
    """Read either a regular chat string or text parts from a compatible server."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(_text_part(part) for part in content)
    raise TypeError("chat content is not text")


def _text_part(part: Any) -> str:
    """Return one compatible text part and ignore non-text parts."""
    if isinstance(part, str):
        return part
    if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
        return part["text"]
    return ""


_integer_or_none = count
