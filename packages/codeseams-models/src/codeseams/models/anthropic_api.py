"""Talk to Anthropic's Messages HTTP API without a vendor SDK."""

from __future__ import annotations

from typing import Any

from .api import DEFAULT_TIMEOUT_SECONDS, Message, ModelError, ThreadUsage, Usage, validate_request
from .http import count, key_from, post_json, split_system

API_VERSION = "2023-06-01"


class Anthropic:
    """POST one Messages request and read its text blocks and token counts."""

    schema_support = "none"
    context_tokens = 200_000
    concurrent_calls = True
    last_usage = ThreadUsage()

    def __init__(
        self, model: str, api_key_env: str | None = "ANTHROPIC_API_KEY",
        base_url: str = "https://api.anthropic.com", timeout: float = DEFAULT_TIMEOUT_SECONDS, **_: Any,
    ) -> None:
        self.model, self.api_key_env = model, api_key_env
        self.base_url, self.timeout = base_url.rstrip("/"), timeout
        self.name = f"anthropic:{model}"
        self.last_usage = Usage()

    def complete(
        self, messages: list[Message], *, schema: dict[str, Any] | None = None,
        max_tokens: int = 1024, temperature: float = 0,
    ) -> str:
        """Make exactly one HTTP request and return the joined text of the answer."""
        validate_request(messages, schema, max_tokens, temperature)
        headers = {"anthropic-version": API_VERSION}
        if key := key_from(self.api_key_env):
            headers["x-api-key"] = key
        system, turns = split_system(messages)
        body: dict[str, Any] = {
            "model": self.model, "max_tokens": max_tokens, "temperature": min(temperature, 1),
            "messages": [{"role": role, "content": text} for role, text in turns],
        }
        if system:
            body["system"] = system
        response = post_json(self.base_url + "/v1/messages", body, headers, self.timeout, "Anthropic")
        try:
            usage = response.get("usage") or {}
            self.last_usage = Usage(count(usage.get("input_tokens")), count(usage.get("output_tokens")))
            return "".join(block["text"] for block in response["content"] if block.get("type") == "text")
        except (AttributeError, KeyError, TypeError) as error:
            raise ModelError("Anthropic response has no text answer") from error
