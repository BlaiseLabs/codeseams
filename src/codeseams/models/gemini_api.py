"""Talk to Google's Gemini generateContent HTTP API without a vendor SDK."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from .api import DEFAULT_TIMEOUT_SECONDS, Message, ModelError, ThreadUsage, Usage, validate_request
from .http import count, key_from, post_json, split_system


class Gemini:
    """POST one generateContent request and read its text parts and token counts."""

    schema_support = "json"
    context_tokens = 1_000_000
    concurrent_calls = True
    last_usage = ThreadUsage()

    def __init__(
        self, model: str, api_key_env: str | None = "GEMINI_API_KEY",
        base_url: str = "https://generativelanguage.googleapis.com", timeout: float = DEFAULT_TIMEOUT_SECONDS, **_: Any,
    ) -> None:
        self.model, self.api_key_env = model, api_key_env
        self.base_url, self.timeout = base_url.rstrip("/"), timeout
        self.name = f"gemini:{model}"
        self.last_usage = Usage()

    def complete(
        self, messages: list[Message], *, schema: dict[str, Any] | None = None,
        max_tokens: int = 1024, temperature: float = 0,
    ) -> str:
        """Make exactly one HTTP request and return the joined text of the first candidate."""
        validate_request(messages, schema, max_tokens, temperature)
        headers = {}
        if key := key_from(self.api_key_env):
            headers["x-goog-api-key"] = key
        system, turns = split_system(messages)
        config: dict[str, Any] = {"maxOutputTokens": max_tokens, "temperature": temperature}
        if schema is not None:
            config["responseMimeType"] = "application/json"
        body: dict[str, Any] = {
            "contents": [{"role": "model" if role == "assistant" else "user", "parts": [{"text": text}]}
                         for role, text in turns],
            "generationConfig": config,
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        url = f"{self.base_url}/v1beta/models/{quote(self.model, safe='')}:generateContent"
        return self._answer(post_json(url, body, headers, self.timeout, "Gemini"))

    def _answer(self, response: Any) -> str:
        """Read the text and usage from one generateContent answer."""
        try:
            usage = response.get("usageMetadata") or {}
            self.last_usage = Usage(count(usage.get("promptTokenCount")), count(usage.get("candidatesTokenCount")))
            parts = response["candidates"][0]["content"]["parts"]
            return "".join(part.get("text", "") for part in parts)
        except (AttributeError, IndexError, KeyError, TypeError) as error:
            raise ModelError("Gemini response has no text answer") from error
