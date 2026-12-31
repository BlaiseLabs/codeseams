"""Count a run's model calls and tokens, and say what they cost in plain words."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from time import perf_counter
from typing import Any

from codeseams.model_rules import forecast, spend
from codeseams.model_rules.cost_cap import CostCapUnpriced, worst_case
from codeseams.model_rules.cost_cap import active as active_cap
from codeseams.model_rules.key_guard import scrub
from codeseams.model_rules.model_names import safe_name
from codeseams.models import Message, Model, ThreadUsage
from codeseams.models import Usage as CallUsage
from codeseams.model_rules.prices import Price

CHARACTERS_PER_TOKEN = 4  # the local estimate when a provider reports no token count, rounded up


def estimate_tokens(text: str) -> int:
    """Estimate the tokens in a text as its characters divided by 4, rounded up."""
    return math.ceil(len(text) / CHARACTERS_PER_TOKEN)


@dataclass
class Usage:
    """Model calls, tokens and cost of one run. Usage figures stay on this machine and go into no request."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    unpriced_calls: int = 0
    estimated_calls: int = 0

    def record(self, input_tokens: int, output_tokens: int, estimated: bool, price: Price | None) -> None:
        """Count one call with its tokens, priced when the model has a price."""
        self.calls += 1
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.estimated_calls += int(estimated)
        if price is None:
            self.unpriced_calls += 1
        else:
            self.cost += price.cost(input_tokens, output_tokens)

    def merge(self, other: Usage) -> None:
        """Add another usage, such as one call group's, to this one."""
        for field in ("calls", "input_tokens", "output_tokens", "cost", "unpriced_calls", "estimated_calls"):
            setattr(self, field, getattr(self, field) + getattr(other, field))

    @property
    def cost_usd(self) -> float | None:
        """Return the cost in US dollars, or None when any call went to a model with no known price."""
        if self.calls == 0:
            return 0.0
        return None if self.unpriced_calls else round(self.cost, 6)

    def as_json(self) -> dict[str, object]:
        """Return the usage record. tokens_estimated is true when any call's tokens are the local estimate."""
        return {"calls": self.calls, "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "tokens_estimated": self.estimated_calls > 0, "cost_usd": self.cost_usd}

    @classmethod
    def from_json(cls, record: dict[str, Any]) -> Usage:
        """Read a usage record back, enough to say it again in words."""
        usage = cls(record["calls"], record["input_tokens"], record["output_tokens"])
        usage.estimated_calls = int(bool(record.get("tokens_estimated")))
        cost = record.get("cost_usd")
        usage.cost, usage.unpriced_calls = (cost, 0) if cost is not None else (0.0, usage.calls)
        return usage

    def cost_words(self) -> str:
        """Say the cost, 0 with no calls, unpriced with no known price, else dollars to 4 places like $0.0123."""
        cost = self.cost_usd
        if self.calls == 0:
            return "0"
        return "unpriced" if cost is None else f"${cost:,.4f}"

    def _marked(self) -> str:
        """Say (estimated) when any token count is the local estimate."""
        return " (estimated)" if self.estimated_calls else ""

    def line(self) -> str:
        """Say how many model calls the run made and what they cost."""
        if self.calls == 0:
            return "Model calls: 0. Tokens: 0. Cost: 0."
        return (f"Model calls: {self.calls:,}. Tokens: {self.input_tokens:,} in, {self.output_tokens:,} out"
                f"{self._marked()}. Cost: {self.cost_words()}.")

    def words(self) -> str:
        """Say calls, tokens and cost in words, such as 3 model calls, 900 tokens in and 40 out, cost unpriced."""
        calls = f"{self.calls:,} model call{'s' if self.calls != 1 else ''}"
        return (f"{calls}, {self.input_tokens:,} tokens in and {self.output_tokens:,} out{self._marked()}, "
                f"cost {self.cost_words()}")


class BusyClock:
    """Add up the wall time while at least one model call is open, so calls running at once count once."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open, self._since, self._total = 0, 0.0, 0.0

    def start(self) -> None:
        """Note that one call began."""
        with self._lock:
            if self._open == 0:
                self._since = perf_counter()
            self._open += 1

    def stop(self) -> None:
        """Note that one call ended, failed or not."""
        with self._lock:
            self._open -= 1
            if self._open == 0:
                self._total += perf_counter() - self._since

    @property
    def seconds(self) -> float:
        """Return the seconds some call was open, counting a call still open up to now."""
        with self._lock:
            return self._total + (perf_counter() - self._since if self._open else 0.0)


class Counted:
    """Wrap a model so every call is counted, the failed ones and the retries too.

    *workers* is how many calls Seams may send this model at once. Counting is safe from several threads. A model
    wrapped while a --max-cost cap is active is held to it, and one wrapped during a run is written down in that
    run's token record and held to its token limits.
    """

    last_usage = ThreadUsage()

    def __init__(self, model: Model, usage: Usage, price: Price | None = None, clock: BusyClock | None = None,
                 workers: int = 1) -> None:
        self.model, self.usage, self.price = model, usage, price
        self.cap = active_cap()
        self.meter, self.forecaster = spend.active(), forecast.active()
        self.name = model.name
        self.clock = clock if clock is not None else BusyClock()
        self.workers = workers
        self.label = ""  # the name people see, such as ollama/gemma3:4b, set by whoever knows the model table
        self.last_usage = CallUsage()
        self._counting = threading.Lock()

    @property
    def seconds(self) -> float:
        """Return the wall time spent inside providers, failed requests included."""
        return self.clock.seconds

    def complete(self, messages: list[Message], **options: Any) -> str:
        """Ask the wrapped model once and count the call, failed or not. A failed call counts no tokens.

        Under a --max-cost cap or a token limit the call is first held to it, so one that could go over is never sent.
        """
        if self.forecaster is not None and self.forecaster.only:
            raise RuntimeError("--estimate must never call a model")
        held, options = self.meter.hold(messages, options) if self.meter is not None else (0, options)
        try:
            worst = self._hold(messages, options)
        except Exception:
            if self.meter is not None:
                self.meter.release(held)
            raise
        self.clock.start()
        began = perf_counter()
        try:
            answer = self.model.complete(messages, **options)
        except Exception:
            self._record((0, 0), False, worst, held, (began, perf_counter()))
            raise
        finally:
            # Provider time stays apart from the scan, checks and report work Seams does.
            self.clock.stop()
        ended = perf_counter()
        self.last_usage = getattr(self.model, "last_usage", None) or CallUsage()
        tokens, estimated = self._tokens(messages, answer)
        self._record(tokens, estimated, worst, held, (began, ended))
        if self.forecaster is not None:
            self.forecaster.saw(self.label or self.name, *tokens, began, ended)
        return scrub(answer) if isinstance(answer, str) else answer

    def _hold(self, messages: list[Message], options: dict[str, Any]) -> float:
        """Hold the call's worst case to the run's cap, raising when it could go over. 0 with no cap."""
        if self.cap is None:
            return 0.0
        if self.price is None:
            raise CostCapUnpriced(self.label or self.name)
        worst = worst_case(messages, options, self.price)
        self.cap.hold(worst)
        return worst

    def _tokens(self, messages: list[Message], answer: object) -> tuple[tuple[int, int], bool]:
        """Return the call's tokens as the provider reported them, estimating any count it left out."""
        reported_in, reported_out = self.last_usage.input_tokens, self.last_usage.output_tokens
        input_tokens = reported_in if isinstance(reported_in, int) else estimate_tokens(_prompt_text(messages))
        output_tokens = reported_out if isinstance(reported_out, int) else estimate_tokens(_text(answer))
        estimated = not (isinstance(reported_in, int) and isinstance(reported_out, int))
        return (input_tokens, output_tokens), estimated

    def _record(self, tokens: tuple[int, int], estimated: bool, worst: float, held: int,
                times: tuple[float, float]) -> None:
        """Count one finished call here, against the run's cap and in the token record."""
        with self._counting:
            self.usage.record(*tokens, estimated, self.price)
        if self.cap is not None and self.price is not None:
            self.cap.settle(worst, tokens, estimated, self.price)
        if self.meter is not None:
            cost = None if self.price is None else round(self.price.cost(*tokens), 8)
            self.meter.settle(held, {"model": self.label or safe_name(self.name), "in": tokens[0], "out": tokens[1], "cost": cost,
                                     "seconds": round(times[1] - times[0], 2), "estimated": estimated})


def _prompt_text(messages: list[Message]) -> str:
    """Join the text of every message the call sent."""
    return "\n\n".join(_text(message.get("content", "")) for message in messages)


def _text(value: object) -> str:
    """Return an answer as text, so its length can be estimated."""
    return value if isinstance(value, str) else str(value or "")
