"""Say what a job will take before it starts, in tokens, money and time, and learn from every run how to say it better."""

from __future__ import annotations

import json
import logging
import math
import os
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter
from typing import Any, TextIO

from codeseams.model_rules import spend
from codeseams.model_rules.settings import own_settings_path

LOG = logging.getLogger("codeseams")
CHARACTERS_PER_TOKEN = 3.6  # names and code take more tokens than plain prose, which is nearer 4
GUESSED_SPEED = 30  # tokens a second, only said as an example until the model has answered once
KEPT_RUNS = 20
CLOSEST, FURTHEST = 0.2, 20.0  # how far past runs may pull a forecast


@dataclass(frozen=True)
class Ask:
    """One model call a job will make. *characters* is its prompt's length, *answer* the tokens its answer should take."""

    characters: int
    answer: int
    group: str = "plan"


@dataclass
class Forecast:
    """What a job should take."""

    label: str
    calls: int
    input_tokens: int
    output_tokens: int
    longest_answer: int
    cost: float | None
    seconds: float | None
    runs: int
    other_seconds: float | None = None
    planned: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def tokens(self) -> int:
        """Return the tokens in and out together, which is what limits count."""
        return self.input_tokens + self.output_tokens

    def as_json(self) -> dict[str, object]:
        """Return the forecast for --json."""
        return {"model": self.label, "calls": self.calls, "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens, "cost_usd": None if self.cost is None else round(self.cost, 6),
                "model_seconds": None if self.seconds is None else round(self.seconds, 1),
                "other_seconds": None if self.other_seconds is None else round(self.other_seconds, 1),
                "based_on_runs": self.runs}

    def line(self) -> str:
        """Say it in one line, for the start of a run."""
        cost = "" if self.cost is None else f", about ${self.cost:,.4f}"
        took = "" if self.seconds is None else f", {duration(self.seconds)}"
        return f"This should take about {rounded(self.tokens):,} tokens{cost}{took} with {self.label}."

    def lines(self) -> list[str]:
        """Say all of it, for --estimate."""
        calls = f"{self.calls:,} call{'s' if self.calls != 1 else ''} to {self.label}"
        lines = [f"Estimate. {calls}", "",
                 f"  Tokens  about {rounded(self.tokens):,}, {rounded(self.input_tokens):,} in and {rounded(self.output_tokens):,} out",
                 f"  Cost    {'no price set for this model' if self.cost is None else f'about ${self.cost:,.4f}'}"]
        if self.seconds is None:
            guess = self.output_tokens / GUESSED_SPEED
            lines.append(f"  Time    not known until this model has answered once. At {GUESSED_SPEED} tokens a second it "
                         f"would be {duration(guess)}")
        else:
            lines.append(f"  Time    {duration(self.seconds)} of waiting for the model")
        if self.other_seconds is not None and self.other_seconds >= 5:
            lines.append(f"          and {duration(self.other_seconds)} for everything else, mostly your tests, going by last time")
        based = f"Based on your last {self.runs} run{'s' if self.runs != 1 else ''} of this with this model." if self.runs else \
            "A first guess. It gets closer once you've run this with this model."
        return [*lines, "", f"{based} An answer Seams has to ask for again adds to it."]


class EstimateShown(Exception):
    """--estimate has printed its forecast, so the run ends here with nothing sent."""


class History:
    """What each model's answers took on this machine. It is shared by every codebase, so a new one starts informed."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or state_folder() / "history.json"
        try:
            found = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            found = {}
        self.runs: dict[str, list[dict[str, Any]]] = found if isinstance(found, dict) else {}

    def of(self, label: str, command: str) -> list[dict[str, Any]]:
        """Return the runs that say most about this job, those of the same command."""
        runs = self.runs.get(label)
        return [run for run in runs if isinstance(run, dict) and run.get("command") == command] if isinstance(runs, list) else []

    def seconds(self, label: str, command: str, tokens: tuple[int, int], at_once: int) -> float | None:
        """Return how long the model takes to read and write *tokens*, or None when it never answered here.

        Runs of the same command have the same mix of reading and writing and the same calls at once, so their
        waiting time per token written is used as it was. Runs of other commands only teach how fast one call reads
        and writes.
        """
        same = _rate(self.of(label, command), "waited")
        if same is not None:
            return tokens[1] * same
        every = self.runs.get(label)
        reads, writes = _two_rates(every if isinstance(every, list) else [])
        return None if writes is None else (tokens[0] * reads + tokens[1] * writes) / max(1, at_once)

    def ratio(self, label: str, command: str, key: str) -> float:
        """Return how far the real tokens were from the planned ones, 1 with nothing to go by."""
        runs = [run for run in self.of(label, command) if run.get(f"planned_{key}")]
        planned = sum(run[f"planned_{key}"] for run in runs)
        return min(FURTHEST, max(CLOSEST, sum(run[key] for run in runs) / planned)) if planned else 1.0

    def other_seconds(self, label: str, command: str) -> float | None:
        """Return the middle time a run of this command spent on anything but the model."""
        found = sorted(run["other"] for run in self.of(label, command) if isinstance(run.get("other"), (int, float)))
        return found[len(found) // 2] if found else None

    def add(self, label: str, run: dict[str, Any]) -> None:
        """Keep one finished run, the newest KEPT_RUNS for each model. A file that cannot be written is no problem."""
        kept = self.runs.get(label)
        self.runs[label] = [*(kept if isinstance(kept, list) else []), run][-KEPT_RUNS:]
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fresh = self.path.with_name(f"{self.path.name}.{os.getpid()}")
            fresh.write_text(json.dumps(self.runs), encoding="utf-8")
            os.replace(fresh, self.path)
        except OSError as error:
            LOG.debug("Could not keep %s: %s", self.path, error)


def state_folder() -> Path:
    """Return the developer's own Seams folder, or SEAMS_STATE_DIR when it is set."""
    return Path(os.environ["SEAMS_STATE_DIR"]) if os.environ.get("SEAMS_STATE_DIR") else own_settings_path().parent


class Forecaster:
    """The forecast of the run in progress. Commands tell it what they are about to ask."""

    def __init__(self, command: str, only: bool, as_json: bool, out: TextIO, err: TextIO) -> None:
        self.command, self.only, self.as_json, self.out, self.err = command, only, as_json, out, err
        self.history = History()
        self.made: Forecast | None = None
        self.began = perf_counter()
        self.seen: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def before(self, asks: Sequence[Ask], groups: Any) -> None:
        """Work out the forecast, hold it to the limits, and say it. With --estimate the run ends here."""
        found = self._work_out(asks, groups)
        self.made = found
        meter = spend.active()
        if self.only:
            self._show(found, meter)
            raise EstimateShown
        if not found.calls:
            return
        if meter is not None:
            meter.expected_answer = found.longest_answer
            meter.refuse_job(found.tokens)
        if not self.as_json:
            print(found.line(), file=self.err, flush=True)

    def _work_out(self, asks: Sequence[Ask], groups: Any) -> Forecast:
        names, planned, totals, costs, seconds, runs = [], {}, [0, 0, 0], [], [], []
        for group in dict.fromkeys(ask.group for ask in asks):
            model, mine = groups.model(group), [ask for ask in asks if ask.group == group]
            label = model.label or model.name
            raw_in = sum(math.ceil(ask.characters / CHARACTERS_PER_TOKEN) for ask in mine)
            raw_out = sum(ask.answer for ask in mine)
            more = self.history.ratio(label, self.command, "out")
            read, wrote = round(raw_in * self.history.ratio(label, self.command, "in")), round(raw_out * more)
            before = planned.get(label, {"in": 0, "out": 0, "calls": 0})
            planned[label] = {"in": before["in"] + raw_in, "out": before["out"] + raw_out, "calls": before["calls"] + len(mine)}
            totals = [totals[0] + read, totals[1] + wrote, max(totals[2], round(max(ask.answer for ask in mine) * more))]
            costs.append(None if model.price is None else model.price.cost(read, wrote))
            seconds.append(self.history.seconds(label, self.command, (read, wrote), min(model.workers, len(mine))))
            runs.append(len(self.history.of(label, self.command)))
            names.append(label)
        shown = " and ".join(dict.fromkeys(names))
        return Forecast(shown, len(asks), totals[0], totals[1], totals[2], None if None in costs else sum(costs),
                        None if None in seconds else sum(seconds), min(runs, default=0),
                        self.history.other_seconds(names[0], self.command) if names else None, planned)

    def _show(self, found: Forecast, meter: spend.Meter | None) -> None:
        limits = meter.left() if meter is not None else []
        if self.as_json:
            left = {key: max(0, limit - used) for key, limit, used in limits}
            print(json.dumps({"estimate": found.as_json(), "tokens_left": left}, indent=2), file=self.out)
            return
        if not found.calls:
            print("Estimate. No model calls, so no tokens.", file=self.out)
            return
        print("\n".join(found.lines()), file=self.out)
        for key, limit, used in limits:
            left = max(0, limit - used)
            fits = "It fits" if found.tokens <= left else "It does not fit"
            print(f"{fits} your limit. {left:,} of {limit:,} tokens are left for {spend.WHERE[key]}.", file=self.out)
        print("Nothing was sent to a model.", file=self.out)

    def saw(self, label: str, read: int, wrote: int, began: float, ended: float) -> None:
        """Note one answered call, with when it began and ended."""
        with self._lock:
            one = self.seen.setdefault(label, {"in": 0, "out": 0, "times": []})
            one["in"] += read
            one["out"] += wrote
            one["times"].append((began, ended))

    def learn(self, finished: bool = True) -> None:
        """Keep what a run took, so the next forecast is closer. One that did not finish only teaches the speed."""
        if not self.seen:
            return
        waited = open_seconds([time for one in self.seen.values() for time in one["times"]])
        for label, one in self.seen.items():
            run = {"command": self.command, "in": one["in"], "out": one["out"],
                   "seconds": round(sum(ended - began for began, ended in one["times"]), 2),
                   "waited": round(open_seconds(one["times"]), 2)}
            plan = self.made.planned.get(label) if self.made else None
            if finished and plan and len(one["times"]) >= plan["calls"]:  # a job cut short says nothing about a whole one
                run.update(planned_in=plan["in"], planned_out=plan["out"],
                           other=round(max(0.0, perf_counter() - self.began - waited), 1))
            self.history.add(label, run)


_active: list[Forecaster] = []


def active() -> Forecaster | None:
    """Return the forecaster of the run in progress, or None."""
    return _active[-1] if _active else None


def before(asks: Sequence[Ask], groups: Any) -> None:
    """Forecast the calls a command is about to make. Does nothing outside a run."""
    if (now := active()) is not None:
        now.before(asks, groups)


def only() -> bool:
    """Say whether this run is only an estimate, so checks that guard real changes can be left out."""
    now = active()
    return now is not None and now.only


@contextmanager
def forecasting(forecaster: Forecaster) -> Iterator[Forecaster]:
    """Forecast the run inside the block."""
    _active.append(forecaster)
    try:
        yield forecaster
    finally:
        _active.remove(forecaster)


class OneModel:
    """A lone model, for commands that load one without call groups."""

    def __init__(self, model: Any) -> None:
        self._model = model

    def model(self, _: str) -> Any:
        """Return the model, whatever the group."""
        return self._model


def _rate(runs: Sequence[Any], key: str) -> float | None:
    """Return the seconds a token took over some runs, or None when they say nothing."""
    kept = [run for run in runs if isinstance(run, dict) and run.get("out", 0) > 0 and run.get(key, 0) > 0]
    return sum(run[key] for run in kept) / sum(run["out"] for run in kept) if kept else None


def _two_rates(runs: Sequence[Any]) -> tuple[float, float | None]:
    """Return the seconds a token read and a token written take, the pair that fits the runs best.

    With runs too alike to tell the two apart, all the time is put on the tokens written.
    """
    kept = [(run["in"], run["out"], run["seconds"]) for run in runs
            if isinstance(run, dict) and run.get("out", 0) > 0 and run.get("in", 0) > 0 and run.get("seconds", 0) > 0]
    reads, both, writes = (sum(a * a for a, _, _ in kept), sum(a * b for a, b, _ in kept), sum(b * b for _, b, _ in kept))
    spread = reads * writes - both * both
    if len(kept) > 1 and spread > 0.01 * reads * writes:
        read_time, write_time = sum(a * s for a, _, s in kept), sum(b * s for _, b, s in kept)
        each = (read_time * writes - write_time * both) / spread, (write_time * reads - read_time * both) / spread
        if min(each) > 0:
            return each
    return 0.0, _rate(runs, "seconds")


def open_seconds(times: Sequence[tuple[float, float]]) -> float:
    """Return the time at least one call was open, so calls running at once count once."""
    total, until = 0.0, -math.inf
    for began, ended in sorted(times):
        total += max(0.0, ended - max(began, until))
        until = max(until, ended)
    return total


def text_tokens(text: str) -> int:
    """Return the tokens a piece of text should take."""
    return math.ceil(len(text) / CHARACTERS_PER_TOKEN)


def rounded(count: int) -> int:
    """Round to two figures, since a forecast is no exact count."""
    if count < 100:
        return count
    step = 10 ** (len(str(count)) - 2)
    return round(count / step) * step


def duration(seconds: float) -> str:
    """Say a time the way people do, such as about 40 seconds or about 3 minutes."""
    if seconds < 1.5:
        return "about a second"
    if seconds < 90:
        whole = round(seconds) if seconds < 10 else round(seconds / 5) * 5
        return f"about {whole} seconds"
    if seconds < 5400:
        minutes = round(seconds / 60)
        return f"about {minutes} minute{'s' if minutes != 1 else ''}"
    return f"about {seconds / 3600:.1f} hours"
