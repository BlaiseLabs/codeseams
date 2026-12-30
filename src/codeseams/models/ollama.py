"""Talk to Ollama's native chat HTTP endpoint."""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.request
from typing import Any

from .api import DEFAULT_TIMEOUT_SECONDS, Message, ModelError, Usage, validate_request
from .openai_compatible import OpenAICompatible, _integer_or_none

MIN_CONTEXT_TOKENS = 8192
DEFAULT_CONTEXT_LIMIT = 128_000
DIGEST_SECONDS = 5.0


class Ollama(OpenAICompatible):
    """Use native Ollama options for context size and disabled thinking."""

    schema_support = "json"
    context_tokens = DEFAULT_CONTEXT_LIMIT

    def __init__(
        self, model: str, base_url: str = "http://127.0.0.1:11434", num_ctx: int = MIN_CONTEXT_TOKENS,
        context_limit: int = DEFAULT_CONTEXT_LIMIT,
        timeout: float = DEFAULT_TIMEOUT_SECONDS, **_: Any,
    ) -> None:
        super().__init__(base_url, model, timeout=timeout)
        if context_limit < MIN_CONTEXT_TOKENS:
            raise ValueError(f"context_limit must be at least {MIN_CONTEXT_TOKENS}")
        self.num_ctx = max(MIN_CONTEXT_TOKENS, num_ctx)
        self.context_tokens = context_limit
        self.name = f"ollama:{model}"

    def complete(
        self, messages: list[Message], *, schema: dict[str, Any] | None = None,
        max_tokens: int = 1024, temperature: float = 0,
    ) -> str:
        """Send one native chat request."""
        validate_request(messages, schema, max_tokens, temperature)
        num_ctx = self._context_for(messages, schema, max_tokens)
        body: dict[str, Any] = {
            "model": self.model, "messages": messages, "stream": False, "think": False,
            "options": {"temperature": temperature, "num_ctx": num_ctx, "num_predict": max_tokens},
        }
        if schema is not None:
            body["format"] = "json"
        response = self._post("/api/chat", body, {"Content-Type": "application/json"})
        try:
            self.last_usage = Usage(
                _integer_or_none(response.get("prompt_eval_count")), _integer_or_none(response.get("eval_count"))
            )
            return response["message"]["content"]
        except (KeyError, TypeError) as error:
            raise ModelError("Ollama response has no chat answer") from error

    def digest(self) -> str | None:
        """Return the digest Ollama lists for this model at `GET /api/tags`, or None when it lists none.

        A name with no tag means the tag latest, as in Ollama. A server that does not answer gives None.
        """
        try:
            with urllib.request.urlopen(f"{self.base_url}/api/tags", timeout=min(self.timeout, DIGEST_SECONDS)) as reply:
                listing = json.load(reply)
        except (urllib.error.URLError, OSError, ValueError):
            return None
        wanted = with_tag(self.model)
        for item in listing.get("models", []) if isinstance(listing, dict) else []:
            names = {with_tag(str(item.get(key))) for key in ("name", "model")} if isinstance(item, dict) else set()
            if wanted in names and isinstance(item.get("digest"), str) and item["digest"].strip():
                return item["digest"].strip()
        return None

    def _context_for(self, messages: list[Message], schema: dict[str, Any] | None, max_tokens: int) -> int:
        """Choose enough context for this complete prompt, without claiming the model has more than it does."""
        required = estimate_tokens(messages, schema) + max_tokens
        if required > self.context_tokens:
            raise ModelError(f"Ollama prompt needs about {required} tokens, above the model limit of "
                             f"{self.context_tokens}; it was not sent")
        return min(self.context_tokens, max(MIN_CONTEXT_TOKENS, self.num_ctx, required))


def with_tag(name: str) -> str:
    """Write an Ollama model name with its tag, so llama3 and llama3:latest name the same model."""
    last = name.rsplit("/", 1)[-1]
    return name if ":" in last else f"{name}:latest"


def estimate_tokens(messages: list[Message], schema: dict[str, Any] | None) -> int:
    """Conservatively estimate request tokens without loading a tokenizer or cutting the prompt."""
    text = "".join(message["content"] for message in messages)
    if schema is not None:
        text += str(schema)
    return len(messages) * 4 + math.ceil(len(text.encode("utf-8")) / 3)
