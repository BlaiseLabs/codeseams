"""Test that model calls sent several at once give the same score, the same stop and the same counts as one at a time."""

from __future__ import annotations

import json
import random
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.model_rules.model_calls import in_order
from codeseams.model_rules.model_groups import CallGroups
from codeseams.model_rules.settings import DEFAULT_VALUES, SettingsError, load_settings
from codeseams.model_rules.usage import BusyClock, Counted, Usage
from codeseams.models import Recorded, ThreadUsage
from codeseams.models import Usage as CallUsage
from codeseams.scoring.score import SourceFile, TooManyUnusable, guess_all, score_project

FIXTURES = Path(__file__).parent / "fixtures"
MODEL_SCRIPT = FIXTURES / "parallel_command_model.py"
TOPICS = ["billing", "shipping", "ledger", "invoice", "refunds", "catalog", "pricing", "coupons", "tax", "stock",
          "orders", "payouts"]


def _project(root: Path) -> Path:
    """Write a small Python shop of twelve files with a purpose line and a few functions each."""
    package = root / "shop"
    package.mkdir(parents=True)
    for number, topic in enumerate(TOPICS):
        body = [f'"""Keep the {topic} rules of the shop."""', ""]
        for index in range(3 + number % 3):
            body += [f"def {topic}_step_{index}(value):", f'    """Run {topic} step {index}."""']
            body += [f"    value = value + {line}" for line in range(index + number % 4 + 1)]
            body += ["    return value", ""]
        (package / f"{topic}.py").write_text("\n".join(body))
    return root


def _score(root: Path, workers: int, log: Path, monkeypatch, capsys, *extra: str) -> dict[str, Any]:
    """Run seams score --format json with the logging command model and the given model_workers."""
    argv = json.dumps([sys.executable, str(MODEL_SCRIPT), str(log)])
    (root / "seams.toml").write_text(f'model_workers = {workers}\n[model]\nprovider = "command"\nargv = {argv}\n')
    monkeypatch.chdir(root)
    code = run(["score", "--format", "json", *extra])
    captured = capsys.readouterr()
    assert code is ExitCode.CLEAN, captured.err
    return json.loads(captured.out)


def _most_at_once(log: Path) -> int:
    """Read the call log and return the most calls that were open at the same moment."""
    events = []
    for line in log.read_text().splitlines():
        what, moment, _ = line.split()
        events.append((float(moment), 0 if what == "end" else 1))
    most = open_now = 0
    for _, starts in sorted(events):
        open_now += 1 if starts else -1
        most = max(most, open_now)
    return most


def _without_timing(report: dict[str, Any]) -> dict[str, Any]:
    """Drop the fields that differ between any two runs, the clock readings and the report's place."""
    return {key: value for key, value in report.items() if key not in {"timing", "report_file"}}


def test_one_worker_and_four_give_the_same_report_and_counts(tmp_path: Path, monkeypatch, capsys) -> None:
    """The same command model gives the same JSON report with model_workers 1 and 4, and 4 really overlaps calls."""
    root = _project(tmp_path / "repo")
    one_log, four_log = tmp_path / "one.log", tmp_path / "four.log"

    one = _score(root, 1, one_log, monkeypatch, capsys, "--new-questions")
    four = _score(root, 4, four_log, monkeypatch, capsys, "--new-questions")

    assert _without_timing(one) == _without_timing(four)
    assert one["usage"]["calls"] == four["usage"]["calls"] == len(one_log.read_text().splitlines()) // 2
    assert len(four_log.read_text().splitlines()) == len(one_log.read_text().splitlines())
    assert one["question_count"] >= 10 and one["planning_score"] is not None
    assert _most_at_once(one_log) == 1
    assert 1 < _most_at_once(four_log) <= 4
    assert four["timing"]["elapsed_seconds"] >= four["timing"]["model_seconds"] > 0
    assert four["timing"]["model_seconds"] < one["timing"]["model_seconds"]


def test_new_questions_ask_every_guess_again_and_a_plain_rerun_reuses_them(tmp_path: Path, monkeypatch, capsys) -> None:
    """--new-questions guesses afresh even when the questions come out the same. A plain rerun makes no calls."""
    root = _project(tmp_path / "repo")
    first = _score(root, 4, tmp_path / "first.log", monkeypatch, capsys, "--new-questions")
    again = _score(root, 4, tmp_path / "again.log", monkeypatch, capsys, "--new-questions")
    reused = _score(root, 4, tmp_path / "reused.log", monkeypatch, capsys)

    assert _without_timing(first) == _without_timing(again)
    assert not (tmp_path / "reused.log").exists()
    assert reused["usage"]["calls"] == 0 and reused["median_lines_read"] == first["median_lines_read"]


class Guesser:
    """A thread-safe fake guess model that takes calls at once, reports tokens per call and logs every call.

    Questions whose number is in *prose* get an answer with no JSON, twice, so they end up unusable.
    """

    concurrent_calls = True
    last_usage = ThreadUsage()

    def __init__(self, prose: set[int] = frozenset()) -> None:
        self.name, self.prose = "fake", prose
        self.calls, self.lock = 0, threading.Lock()
        self.open_now = self.most = 0

    def complete(self, messages: list[dict[str, str]], **_: object) -> str:
        question = messages[0]["content"].rpartition("\nQUESTION\n")[2]
        number = int(question.split()[-1].rstrip("?"))
        with self.lock:
            self.calls += 1
            self.open_now += 1
            self.most = max(self.most, self.open_now)
        time.sleep(random.uniform(0.001, 0.01))  # finish out of order
        self.last_usage = CallUsage(100 + number, number)
        with self.lock:
            self.open_now -= 1
        return "I would look around." if number in self.prose else json.dumps({"files": [number % 3 + 1]})


FILES = [SourceFile("a.py", 10, "Do a.", (), ""), SourceFile("b.py", 20, "Do b.", (), ""),
         SourceFile("c.py", 30, "Do c.", (), "")]


def _questions(count: int) -> list[dict[str, Any]]:
    return [{"id": f"q{number}", "question": f"Where is case {number}?", "answer_file": "b.py"}
            for number in range(count)]


def test_guesses_at_once_keep_their_order_and_count_every_token() -> None:
    """Four workers give the same results and the same calls and tokens as one, while calls really overlap."""
    one, four = Counted(Guesser(), Usage(), workers=1), Counted(Guesser(), Usage(), workers=4)

    assert guess_all(one, _questions(40), FILES) == guess_all(four, _questions(40), FILES)
    assert one.usage == four.usage
    assert four.usage.calls == 40 and four.usage.input_tokens == sum(100 + n for n in range(40))
    assert four.usage.output_tokens == sum(range(40)) and four.usage.estimated_calls == 0
    assert one.model.most == 1 and four.model.most > 1


def test_the_twenty_percent_stop_is_the_same_with_four_workers() -> None:
    """The run stops on the same question with the same unusable list, and later calls not yet started never run."""
    prose = {2, 4, 6, 8, 10, 30}
    outcomes = []
    for workers in (1, 4):
        model = Counted(Guesser(prose), Usage(), workers=workers)
        with pytest.raises(TooManyUnusable) as stopped:
            guess_all(model, _questions(20), FILES)
        outcomes.append((str(stopped.value), stopped.value.unusable))
        assert model.usage.calls == model.model.calls  # every call made is counted, the retries too
        stop_calls = 11 + 5  # q0 to q10 are asked, and the five unusable ones are asked twice
        assert stop_calls <= model.usage.calls <= stop_calls + 2 * (workers - 1)
    assert outcomes[0] == outcomes[1]
    assert [item["id"] for item in outcomes[0][1]] == ["q2", "q4", "q6", "q8", "q10"]


def test_a_provider_that_does_not_say_it_takes_calls_at_once_gets_one_worker() -> None:
    """model_workers applies only to providers with concurrent_calls true. Others are asked one call at a time."""

    class Plain:
        name = "plain"

    class Able(Plain):
        concurrent_calls = True

    groups = CallGroups({"plan": {"provider": "x"}, "guess": {"provider": "y"}},
                        lambda config: Able() if config["provider"] == "y" else Plain(), workers=4)

    assert groups.model("plan").workers == 1 and groups.model("guess").workers == 4
    assert Recorded("unused.json").concurrent_calls is True
    assert Recorded("unused.json", provider=Plain()).concurrent_calls is False


def test_recorded_answers_give_the_same_score_with_one_and_four_workers(tmp_path: Path) -> None:
    """Recording with calls at once keeps every answer, and replaying with 1 or 4 workers gives the same report."""
    root = _project(tmp_path / "repo")
    recording = tmp_path / "answers.json"
    questions = [{"id": f"q{n}", "question": f"Where is case {n}?", "answer_file": f"shop/{TOPICS[n % 12]}.py",
                  "definition": f"{TOPICS[n % 12]}_step_0"} for n in range(40)]
    maker = Counted(Recorded(recording, provider=Guesser()), Usage(), workers=4)
    made = score_project(root, None, maker, questions=lambda _: questions)

    reports = [score_project(root, None, Counted(Recorded(recording), Usage(), workers=workers),
                             questions=lambda _: questions) for workers in (1, 4)]

    assert len(json.loads(recording.read_text())) == maker.model.provider.calls == 40
    assert made == reports[0] == reports[1]


def test_in_order_reads_results_in_order_and_cancels_what_has_not_started() -> None:
    """Results come back in the items' order, and leaving early makes no call past the window of workers."""
    started: list[int] = []

    def work(item: int) -> int:
        started.append(item)
        time.sleep(0.01 * (5 - item % 5))
        return item * 2

    with in_order(work, list(range(10)), 3) as pending:
        assert [item.result() for item in pending] == [n * 2 for n in range(10)]
    started.clear()
    with pytest.raises(StopIteration), in_order(work, list(range(100)), 2) as pending:
        next(pending).result()
        raise StopIteration
    assert sorted(started) == [0, 1]  # the one read and the one sent with it, nothing after


def test_the_busy_clock_counts_calls_at_once_one_time() -> None:
    """Two calls that overlap fully count their shared time once, so model seconds never pass elapsed seconds."""
    clock = BusyClock()
    began = time.perf_counter()
    clock.start()
    clock.start()
    time.sleep(0.05)
    clock.stop()
    clock.stop()
    assert 0.05 <= clock.seconds <= time.perf_counter() - began


def test_model_workers_defaults_to_four_and_refuses_bad_values(tmp_path: Path) -> None:
    """The setting is a whole number from 1 to 32, 4 when not set."""
    assert DEFAULT_VALUES["model_workers"] == 4 and load_settings(tmp_path).get("model_workers") == 4
    (tmp_path / "seams.toml").write_text("model_workers = 1\n")
    assert load_settings(tmp_path).get("model_workers") == 1
    for bad in ("0", "33", "true", '"4"', "2.5"):
        (tmp_path / "seams.toml").write_text(f"model_workers = {bad}\n")
        with pytest.raises(SettingsError, match="model_workers must be a whole number from 1 to 32"):
            load_settings(tmp_path)
