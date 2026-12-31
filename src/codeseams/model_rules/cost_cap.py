"""Hold a run to its --max-cost cap, refusing any model call whose worst case would take the run over it."""

from __future__ import annotations

import argparse
import json
import math
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any, Protocol

STOPPED_REASON = "max_cost"
CAP_CHARACTERS_PER_TOKEN = 3  # a careful count of a prompt's tokens before it is sent, rounded up
DEFAULT_MAX_TOKENS = 1024  # what every built-in provider answers with when a call sets no max_tokens
SLACK = 1e-12  # floating point noise allowed, so a total exactly equal to the cap is never refused
MAX_COST_HELP = ("Stop before any model call whose worst case, its prompt tokens plus its max_tokens at the model's "
                 "price, would take this run's cost over USD US dollars, such as 0.50. A total equal to the cap is allowed. A "
                 "stopped run exits 3.")


class PriceLike(Protocol):
    """What the cap needs of a price, the cost of a call's tokens."""

    def cost(self, input_tokens: int, output_tokens: int) -> float:
        """Return the cost in US dollars of one call's tokens."""


class Tally(Protocol):
    """What the cap needs to count the run's calls, such as codeseams.usage.Usage."""

    def record(self, input_tokens: int, output_tokens: int, estimated: bool, price: Any) -> None:
        """Count one call."""

    def as_json(self) -> dict[str, object]:
        """Return the usage record."""


class CostCapReached(Exception):
    """The next model call could take the run over its --max-cost cap, so it was not made."""

    def __init__(self, cap: float, spent: float, worst: float, calls: int) -> None:
        self.cap, self.spent, self.worst, self.calls = cap, spent, worst, calls
        call_words = f"{calls:,} model call{'s' if calls != 1 else ''}"
        super().__init__(
            f"Stopped at the cost cap. The next model call could cost up to {dollars(worst)}, which would bring "
            f"this run to {dollars(spent + worst)}, over --max-cost {dollars(cap)}. This run spent "
            f"{dollars(spent)} on {call_words} and made no more.")


class CostCapUnpriced(Exception):
    """A model with no known price cannot be held to a cap, so the run refuses to call it."""

    def __init__(self, label: str) -> None:
        self.label = label
        super().__init__(
            f"--max-cost cannot hold for {label} since Seams knows no price for it. Set one in "
            f'[tool.seams.prices."{label}"] with input_per_mtok and output_per_mtok, 0 for a free local model. '
            "No model was called.")


class CostCap:
    """The run's cap. Each call holds its worst case until it ends, so calls running at once cannot overshoot."""

    def __init__(self, limit: float, tally: Tally) -> None:
        self.limit, self.tally = limit, tally
        self.spent, self.held, self.calls = 0.0, 0.0, 0
        self._lock = threading.Lock()

    def hold(self, worst: float) -> None:
        """Hold *worst* for a call about to be made, or raise CostCapReached when it could go over the cap."""
        with self._lock:
            if self.spent + self.held + worst - self.limit > SLACK:
                raise CostCapReached(self.limit, self.spent + self.held, worst, self.calls)
            self.held += worst

    def settle(self, worst: float, tokens: tuple[int, int], estimated: bool, price: PriceLike) -> None:
        """Let go of a finished call's hold and add what it really cost. A failed call has (0, 0) tokens."""
        with self._lock:
            self.held = max(0.0, self.held - worst)
            self.spent += price.cost(*tokens)
            self.calls += 1
            self.tally.record(tokens[0], tokens[1], estimated, price)

    def stop_record(self, error: CostCapReached) -> dict[str, object]:
        """Return the JSON a stopped run prints, with stopped_reason set to max_cost and the run's usage."""
        return {"stopped_reason": STOPPED_REASON, "max_cost_usd": self.limit, "spent_usd": round(error.spent, 6),
                "next_call_worst_usd": round(error.worst, 6), "message": str(error), "usage": self.tally.as_json()}


def worst_case(messages: Sequence[Any], options: dict[str, Any], price: PriceLike) -> float:
    """Return a call's worst cost, its prompt tokens plus its max_tokens at the model's price.

    The prompt tokens are the characters of the messages and the schema divided by 3, rounded up, a careful
    count since most tokenizers give about 4 characters a token.
    """
    schema = options.get("schema")
    text = "\n\n".join(str(message.get("content", "")) for message in messages)
    text += json.dumps(schema) if schema is not None else ""
    max_tokens = options.get("max_tokens", DEFAULT_MAX_TOKENS)
    return price.cost(math.ceil(len(text) / CAP_CHARACTERS_PER_TOKEN), int(max_tokens))


def max_cost(text: str) -> float:
    """Read a --max-cost value, a plain number of US dollars of 0 or more. Anything else exits 2 from argparse."""
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number of US dollars of 0 or more, such as 0.50")
    return abs(value)  # -0 is 0


def add_option(parser: argparse.ArgumentParser) -> None:
    """Add --max-cost to a command that can call a model."""
    parser.add_argument("--max-cost", type=max_cost, default=None, dest="max_cost", metavar="USD",
                        help=MAX_COST_HELP)


def dollars(value: float) -> str:
    """Say an amount of US dollars to 4 places, or to 6 when it is under a hundredth of a cent."""
    return f"${value:,.4f}" if value == 0 or value >= 0.0001 else f"${value:,.6f}"


_active: list[CostCap] = []


def active() -> CostCap | None:
    """Return the cap of the run in progress, or None when it has none."""
    return _active[-1] if _active else None


@contextmanager
def capped(cap: CostCap | None) -> Iterator[CostCap | None]:
    """Hold every counted model made inside the block to *cap*. None leaves the run uncapped."""
    if cap is None:
        yield None
        return
    _active.append(cap)
    try:
        yield cap
    finally:
        _active.remove(cap)
