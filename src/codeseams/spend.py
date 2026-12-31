"""Keep a record of the tokens Seams uses on one codebase, and stop before a call that would pass a limit."""

from __future__ import annotations

import json
import logging
import math
import threading
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

LOG = logging.getLogger("codeseams")
# A folder that ignores itself, so the record never shows up in git and no file of the project's changes.
LEDGER_FILE = Path(".seams") / "local" / "usage.jsonl"
CAREFUL_CHARACTERS_PER_TOKEN = 3  # a careful count of a prompt's tokens before it is sent, rounded up
DEFAULT_MAX_TOKENS = 1024  # what every built-in provider answers with when a call sets no max_tokens
SMALLEST_ANSWER = 256  # with less room than this an answer would be cut off, so the call is not made
LIMIT_KEYS = ("tokens_per_run", "tokens_per_day", "tokens_per_month", "tokens_total")
WHERE = {"tokens_per_run": "this run", "tokens_per_day": "today", "tokens_per_month": "this month",
         "tokens_total": "this codebase"}
STOPPED_REASON = "token_limit"


class TokenLimitReached(Exception):
    """The next model call could pass a token limit, so it was not made."""

    def __init__(self, key: str, limit: int, used: int, needs: int, before_any: bool = False) -> None:
        self.key, self.limit, self.used, self.needs = key, limit, used, needs
        name = "--max-tokens" if key == "max_tokens" else key
        start = "Not started, to stay inside your token limit" if before_any else "Stopped at your token limit"
        what = "This job would take about" if before_any else "The next model call needs room for"
        super().__init__(f"{start}. {what} {needs:,} tokens, and {max(0, limit - used):,} of {limit:,} are left for "
                         f"{WHERE.get(key, 'this run')} ({name}). "
                         + ("Nothing was sent to a model." if before_any else "That call was not made."))


class SpendNotKept(Exception):
    """The record cannot be written, so a limit that rests on it cannot be kept."""


@dataclass(frozen=True)
class Limits:
    """The most tokens Seams may use, in and out together, by run, day, month and codebase. None is no limit."""

    values: Mapping[str, int]
    run_name: str = "tokens_per_run"

    @classmethod
    def read(cls, settings: Any, max_tokens: int | None = None) -> Limits:
        """Take the limits from the settings. --max-tokens stands in for tokens_per_run."""
        table = (settings.get("limits") or {}) if settings is not None and hasattr(settings, "get") else {}
        values = {key: table[key] for key in LIMIT_KEYS if key in table}
        if max_tokens is None:
            return cls(values)
        return cls({**values, "tokens_per_run": max_tokens}, "max_tokens")

    @property
    def lasting(self) -> bool:
        """Say whether a limit reaches past this run, so it needs the record."""
        return any(key != "tokens_per_run" for key in self.values)


def check_limits(table: Any, prefix: str) -> None:
    """Refuse a limits table with an unknown key or a value that is no whole number of tokens. Raises ValueError."""
    if not isinstance(table, Mapping):
        raise ValueError(f"[{prefix}] must be a table")  # noqa: TRY004 - the settings reader turns ValueError into its own error
    for key, value in table.items():
        if key not in LIMIT_KEYS:
            raise ValueError(f"[{prefix}] has no setting {key}. It takes {', '.join(LIMIT_KEYS)}")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"[{prefix}] {key} must be a whole number of tokens, 0 or more")


class Ledger:
    """One line per model call in .seams/local/usage.jsonl. Names, counts and times only, never code or prompts."""

    def __init__(self, root: Path) -> None:
        self.path = root / LEDGER_FILE
        self.calls: list[dict[str, Any]] = []
        self.unreadable = 0
        self._read_to = 0
        self._lock = threading.Lock()

    def refresh(self) -> list[dict[str, Any]]:
        """Read the lines added since last time, by this run or another one, and return every call."""
        with self._lock:
            try:
                with self.path.open("rb") as file:
                    file.seek(self._read_to)
                    fresh = file.read()
            except FileNotFoundError:
                return self.calls
            whole = fresh[:fresh.rfind(b"\n") + 1]  # another run may be half way through writing a line
            self._read_to += len(whole)
            for line in whole.splitlines():
                self._take(line)
            return self.calls

    def _take(self, line: bytes) -> None:
        try:
            item = json.loads(line)
            item["tokens"] = int(item["in"]) + int(item["out"])
            item["day"] = str(item["at"])[:10]
            if item["in"] < 0 or item["out"] < 0:
                raise ValueError("tokens can't be negative")
        except (ValueError, KeyError, TypeError):
            self.unreadable += 1
            return
        self.calls.append(item)

    def add(self, call: Mapping[str, Any] | None) -> None:
        """Write one call down at once, so a run that is stopped or killed is still counted.

        None writes no line, and only proves the record can be written. Raises OSError when it cannot.
        """
        folder = self.path.parent
        with self._lock:
            folder.mkdir(parents=True, exist_ok=True)
            ignore = folder / ".gitignore"
            if not ignore.exists():
                ignore.write_text("*\n", encoding="utf-8")
            with self.path.open("ab") as file:
                file.write(json.dumps(call).encode("utf-8") + b"\n" if call is not None else b"")

    def used(self, key: str, run: str, now: datetime) -> int:
        """Return the tokens used in the stretch one limit covers."""
        day = now.date().isoformat()
        tests = {"tokens_per_run": lambda item: item.get("run") == run, "tokens_per_day": lambda item: item["day"] == day,
                 "tokens_per_month": lambda item: item["day"][:7] == day[:7], "tokens_total": lambda item: True}
        return sum(item["tokens"] for item in self.calls if tests[key](item))


class Meter:
    """Counts one run into the ledger and holds it to the limits. Safe for calls running at once."""

    def __init__(self, root: Path, command: str, limits: Limits) -> None:
        self.command, self.limits, self.run = command, limits, uuid.uuid4().hex[:12]
        self.ledger = Ledger(root)
        self.expected_answer: int | None = None  # tokens the forecast expects of the longest answer
        self._held = 0
        self._own = 0
        self._ready = False
        self._lock = threading.Lock()

    @property
    def used(self) -> int:
        """Return the tokens this run has used."""
        return self._own

    def move_to(self, root: Path) -> None:
        """Count into another codebase, for a run on a link, whose copy has a record of its own."""
        self.ledger = Ledger(root)

    def left(self) -> list[tuple[str, int, int]]:
        """Return each limit with the tokens used in its stretch so far."""
        if self.limits.lasting:
            self.ledger.refresh()
        now = datetime.now().astimezone()
        return [(key, limit, self._own if key == "tokens_per_run" else self.ledger.used(key, self.run, now))
                for key, limit in self.limits.values.items()]

    def refuse_job(self, tokens: int) -> None:
        """Refuse a job whose forecast alone passes a limit, before anything is sent."""
        for key, limit, used in self.left():
            if used + tokens > limit:
                raise TokenLimitReached(self._name(key), limit, used, tokens, before_any=True)

    def hold(self, messages: Sequence[Any], options: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Keep room for a call's whole prompt and longest answer, or raise when a limit leaves too little.

        When there is room for the answer the forecast expects but not for the longest one the call allows, the call
        goes ahead with a shorter longest answer, so the limit holds either way.
        """
        if not self.limits.values:
            return 0, options
        self._check_record()
        prompt = careful_count(messages, options.get("schema"))
        longest = int(options.get("max_tokens", DEFAULT_MAX_TOKENS))
        enough = min(longest, max(SMALLEST_ANSWER, 2 * (self.expected_answer or DEFAULT_MAX_TOKENS)))
        with self._lock:
            room = longest
            for key, limit, used in self.left():
                room = min(room, limit - used - self._held - prompt)
                if room < enough:
                    raise TokenLimitReached(self._name(key), limit, used + self._held, prompt + enough)
            self._held += prompt + room
        return prompt + room, {**options, "max_tokens": room} if room < longest else options

    def _check_record(self) -> None:
        """Before the first call, make sure a limit that reaches past this run can be kept."""
        if self._ready or not self.limits.lasting:
            return
        try:
            self.ledger.add(None)
        except OSError as error:
            raise SpendNotKept(_cannot_keep(error)) from error
        self._ready = True

    def release(self, held: int) -> None:
        """Let go of the room of a call that was not sent after all."""
        with self._lock:
            self._held = max(0, self._held - held)

    def _name(self, key: str) -> str:
        return self.limits.run_name if key == "tokens_per_run" else key

    def settle(self, held: int, call: Mapping[str, Any]) -> None:
        """Let go of a finished call's room and write down what it used."""
        line = {"at": datetime.now().astimezone().isoformat(timespec="seconds"), "run": self.run,
                "command": self.command, **call}
        with self._lock:
            self._own += int(call["in"]) + int(call["out"])
            try:
                self.ledger.add(line)
            except OSError as error:
                if self.limits.lasting:
                    raise SpendNotKept(_cannot_keep(error)) from error
                LOG.warning("Seams could not write %s, so this run is not in seams usage.", LEDGER_FILE.as_posix())
            finally:
                self._held = max(0, self._held - held)

    def stop_record(self, error: TokenLimitReached) -> dict[str, object]:
        """Return the JSON a stopped run prints."""
        return {"stopped_reason": STOPPED_REASON, "limit": error.key, "limit_tokens": error.limit,
                "used_tokens": error.used, "needs_tokens": error.needs, "run_tokens": self._own, "message": str(error)}


def _cannot_keep(error: OSError) -> str:
    return (f"Seams could not write {LEDGER_FILE.as_posix()} ({error.strerror}), so it cannot keep your token limit. "
            "No more calls were made.")


def careful_count(messages: Sequence[Any], schema: object = None) -> int:
    """Return a high count of the tokens a prompt and its schema take."""
    text = "\n\n".join(str(message.get("content", "")) for message in messages)
    text += json.dumps(schema) if schema is not None else ""
    return math.ceil(len(text) / CAREFUL_CHARACTERS_PER_TOKEN)


_active: list[Meter] = []


def active() -> Meter | None:
    """Return the meter of the run in progress, or None when it has none."""
    return _active[-1] if _active else None


@contextmanager
def metered(meter: Meter) -> Iterator[Meter]:
    """Count every model call made inside the block with *meter*."""
    _active.append(meter)
    try:
        yield meter
    finally:
        _active.remove(meter)
