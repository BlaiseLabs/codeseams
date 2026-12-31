"""Replay deterministic answers and optionally record another provider."""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any

from codeseams.model_rules.key_guard import scrub

from .api import Message, Model, ModelError, ThreadUsage, Usage, validate_request

_WRITING = threading.Lock()  # one call at a time reads or writes the recordings file


class Recorded:
    """Read answers keyed by a stable hash of the complete request."""

    schema_support = "schema"
    context_tokens = 128_000
    last_usage = ThreadUsage()

    def __init__(self, path: Path | str, provider: Model | None = None, **_: Any) -> None:
        self.path, self.provider = Path(path), provider
        self.name, self.last_usage = "recorded", Usage()

    @property
    def concurrent_calls(self) -> bool:
        """Replaying is safe at once. Recording also needs the wrapped provider to take calls at once."""
        return self.provider is None or bool(getattr(self.provider, "concurrent_calls", False))

    def complete(
        self, messages: list[Message], *, schema: dict[str, Any] | None = None,
        max_tokens: int = 1024, temperature: float = 0,
    ) -> str:
        """Replay an answer or explicitly record one from the wrapped provider."""
        validate_request(messages, schema, max_tokens, temperature)
        key = request_hash(messages, schema, max_tokens, temperature)
        with _WRITING:  # never read the file halfway through another call's write
            records = self._read()
        if key in records:
            answer, usage = _answer_and_usage(records[key])
            self.last_usage = usage
            return answer
        if self.provider is None:
            raise ModelError(f"no recorded answer for request {key}")
        answer = self.provider.complete(messages, schema=schema, max_tokens=max_tokens, temperature=temperature)
        usage = self.provider.last_usage
        self._save(key, {"text": answer, "usage": {"input_tokens": usage.input_tokens,
                                                   "output_tokens": usage.output_tokens}})
        self.last_usage = usage
        return answer

    def _save(self, key: str, record: dict[str, Any]) -> None:
        """Add one recorded answer, reading the file again so answers recorded at the same time all stay."""
        with _WRITING:
            records = self._read()
            records[key] = record
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(scrub(json.dumps(records, indent=2, sort_keys=True)) + "\n", encoding="utf-8")

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ModelError(f"could not read recorded answers at {self.path}") from error
        if not isinstance(data, dict):
            raise ModelError("recorded answers must be a JSON object")
        return data


def request_hash(messages: list[Message], schema: dict[str, Any] | None, max_tokens: int, temperature: float) -> str:
    """Return the stable key for a complete request."""
    request = {"messages": messages, "schema": schema, "max_tokens": max_tokens, "temperature": temperature}
    return hashlib.sha256(json.dumps(request, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _answer_and_usage(record: Any) -> tuple[str, Usage]:
    """Support concise string recordings and recordings carrying usage."""
    if isinstance(record, str):
        return record, Usage()
    if not isinstance(record, dict) or not isinstance(record.get("text"), str):
        raise ModelError("recorded answer has invalid format")
    usage = record.get("usage", {})
    if not isinstance(usage, dict):
        usage = {}
    return record["text"], Usage(usage.get("input_tokens"), usage.get("output_tokens"))
