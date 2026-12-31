"""Run a configured command as a text model provider."""

from __future__ import annotations

import subprocess
from typing import Any

from .api import DEFAULT_TIMEOUT_SECONDS, Message, ModelError, ModelTimeout, ThreadUsage, Usage, validate_request


class Command:
    """Write a rendered prompt to stdin and read UTF-8 stdout."""

    schema_support = "none"
    context_tokens = 128_000
    concurrent_calls = True
    last_usage = ThreadUsage()

    def __init__(self, argv: list[str], timeout: float = DEFAULT_TIMEOUT_SECONDS, **_: Any) -> None:
        if not argv or not all(isinstance(item, str) for item in argv):
            raise ValueError("argv must be a non-empty list of strings")
        self.argv, self.timeout = argv, timeout
        self.name, self.last_usage = f"command:{argv[0]}", Usage()

    def complete(
        self, messages: list[Message], *, schema: dict[str, Any] | None = None,
        max_tokens: int = 1024, temperature: float = 0,
    ) -> str:
        """Run the command once, with no implicit retry."""
        validate_request(messages, schema, max_tokens, temperature)
        prompt = "\n\n".join(f"{message['role']}: {message['content']}" for message in messages)
        try:
            result = subprocess.run(
                self.argv, input=prompt, capture_output=True, text=True, encoding="utf-8",
                timeout=self.timeout, check=True,
            )
        except subprocess.TimeoutExpired as error:
            raise ModelTimeout(f"model command timed out after {self.timeout:g} seconds") from error
        except OSError as error:
            # Windows leaves the program's name out of its own message.
            raise ModelError(f"model command failed: {self.argv[0]} could not start. {error}") from error
        except subprocess.CalledProcessError as error:
            detail = error.stderr or ""
            if not detail:
                detail = str(error)
            raise ModelError(f"model command failed: {detail.strip()}") from error
        self.last_usage = Usage()
        return result.stdout
