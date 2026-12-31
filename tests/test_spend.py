"""Test the token record, the token limits, the estimate before a job and seams usage."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from test_packages import SHOP

import codeseams.cli
import codeseams.packaging.package_cli
from codeseams.model_rules import forecast, spend
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.model_rules.forecast import Ask, Forecaster, History, OneModel, duration, open_seconds, rounded
from codeseams.models import Usage as CallUsage
from codeseams.model_rules.prices import Price
from codeseams.model_rules.settings import SettingsError, load_settings
from codeseams.model_rules.spend import Ledger, Limits, Meter, SpendNotKept, TokenLimitReached
from codeseams.split.link import _own_records
from codeseams.split.reasons import SplitRefused
from codeseams.model_rules.usage import Counted, Usage


class Fixed:
    """A fake model that reports 100 tokens in and 40 out, and keeps the options of each call."""

    name = "fake"

    def __init__(self, answer: str = "{}", fail: bool = False) -> None:
        self.answer, self.fail, self.seen, self.last_usage = answer, fail, [], CallUsage()

    def complete(self, messages, **options: object) -> str:
        self.seen.append(options)
        if self.fail:
            raise RuntimeError("no answer")
        self.last_usage = CallUsage(100, 40)
        return self.answer


def _meter(root: Path, **limits: int) -> Meter:
    return Meter(root, "split", Limits(limits))


def _counted(model: Fixed, meter: Meter, price: Price | None = None) -> Counted:
    with spend.metered(meter):
        counted = Counted(model, Usage(), price)
    counted.label = "ollama/fake"
    return counted


ASK = [{"role": "user", "content": "x" * 300}]  # 100 tokens by the careful count


def test_every_call_is_written_down_at_once_with_no_code_in_it(tmp_path: Path) -> None:
    model = _counted(Fixed(), _meter(tmp_path), Price(1.0, 10.0))
    model.complete(ASK)
    model.complete(ASK)

    lines = (tmp_path / ".seams/local/usage.jsonl").read_text().splitlines()
    first = json.loads(lines[0])
    assert len(lines) == 2 and "xxx" not in "".join(lines)
    assert (first["command"], first["model"], first["in"], first["out"], first["cost"]) == ("split", "ollama/fake", 100, 40, 0.0005)
    assert set(first) == {"at", "run", "command", "model", "in", "out", "cost", "seconds", "estimated"}


def test_the_record_never_shows_up_in_git(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    _counted(Fixed(), _meter(tmp_path)).complete(ASK)
    shown = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=tmp_path, capture_output=True, text=True, check=True)
    assert shown.stdout == ""


def test_a_failed_call_is_written_down_and_lets_go_of_its_room(tmp_path: Path) -> None:
    meter = _meter(tmp_path, tokens_per_run=2000)
    with pytest.raises(RuntimeError, match="no answer"):
        _counted(Fixed(fail=True), meter).complete(ASK, max_tokens=1000)
    assert meter._held == 0 and Ledger(tmp_path).refresh()[0]["tokens"] == 0


@pytest.mark.parametrize("key", ["tokens_per_run", "tokens_per_day", "tokens_per_month", "tokens_total"])
def test_a_limit_stops_the_call_that_could_pass_it(tmp_path: Path, key: str) -> None:
    fake = Fixed()
    model = _counted(fake, _meter(tmp_path, **{key: 500}))
    model.complete(ASK, max_tokens=300)
    with pytest.raises(TokenLimitReached) as stop:
        model.complete(ASK, max_tokens=300)
    assert len(fake.seen) == 1 and (stop.value.key, stop.value.used) == (key, 140)
    assert "360 of 500 are left" in str(stop.value) and "That call was not made" in str(stop.value)


def test_lasting_limits_count_earlier_runs_and_a_run_limit_does_not(tmp_path: Path) -> None:
    _counted(Fixed(), _meter(tmp_path)).complete(ASK)
    _counted(Fixed(), _meter(tmp_path, tokens_per_run=450)).complete(ASK, max_tokens=300)
    with pytest.raises(TokenLimitReached):
        _counted(Fixed(), _meter(tmp_path, tokens_total=450)).complete(ASK, max_tokens=300)


def test_old_calls_leave_the_day_and_the_month_alone(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path)
    ledger.add({"at": "2020-01-01T10:00:00+00:00", "run": "a", "command": "split", "model": "m", "in": 900, "out": 90})
    assert [used for _, _, used in _meter(tmp_path, tokens_per_day=5, tokens_per_month=5, tokens_total=5).left()] == [0, 0, 990]


def test_a_long_allowance_is_shortened_when_the_expected_answer_still_fits(tmp_path: Path) -> None:
    """A split allows 12,000 tokens for an answer that takes about 300, and a 4,000 limit must not stop it."""
    fake, meter = Fixed(), _meter(tmp_path, tokens_per_run=4000)
    meter.expected_answer = 300
    _counted(fake, meter).complete(ASK, max_tokens=12_000)
    assert fake.seen[0]["max_tokens"] == 3900


def test_without_a_limit_a_call_goes_out_as_it_was(tmp_path: Path) -> None:
    fake = Fixed()
    _counted(fake, _meter(tmp_path)).complete(ASK, max_tokens=12_000)
    assert fake.seen == [{"max_tokens": 12_000}]


def test_a_record_that_cannot_be_written_stops_a_lasting_limit_before_any_call(tmp_path: Path) -> None:
    (tmp_path / ".seams").write_text("a file where the folder should be")
    fake = Fixed()
    with pytest.raises(SpendNotKept, match="cannot keep your token limit"):
        _counted(fake, _meter(tmp_path, tokens_total=9999)).complete(ASK)
    assert fake.seen == []
    assert _counted(fake, _meter(tmp_path)).complete(ASK) == "{}"  # with no limit the work goes on


def test_broken_and_negative_lines_are_left_out_and_counted(tmp_path: Path) -> None:
    _counted(Fixed(), _meter(tmp_path)).complete(ASK)
    with (tmp_path / spend.LEDGER_FILE).open("a") as file:
        file.write('not json\n{"at": "2026-01-01", "in": -5000, "out": 0}\n{"at": "2026-01-01", "in": 5')
    ledger = Ledger(tmp_path)
    assert [item["tokens"] for item in ledger.refresh()] == [140] and ledger.unreadable == 2


@pytest.mark.parametrize("line", ["tokens_per_run = -1", "tokens_per_run = true", 'tokens_per_day = "9"', "tokens_per_week = 5"])
def test_a_bad_limit_is_a_settings_error(tmp_path: Path, line: str) -> None:
    (tmp_path / "seams.toml").write_text(f"[limits]\n{line}\n")
    with pytest.raises(SettingsError, match=r"\[limits\]"):
        load_settings(tmp_path)


def test_a_forecast_learns_from_runs_with_the_same_model_and_command() -> None:
    history = History()
    assert history.seconds("m", "split", (100, 100), 1) is None and history.ratio("m", "split", "out") == 1.0
    history.add("m", {"command": "split", "in": 1000, "out": 500, "seconds": 20, "waited": 10, "planned_in": 1000,
                      "planned_out": 250, "other": 60})
    again = History()
    assert again.ratio("m", "split", "out") == 2.0 and again.ratio("m", "score", "out") == 1.0
    assert again.seconds("m", "split", (1000, 1000), 4) == 20  # the waiting it saw already had calls side by side
    assert again.seconds("m", "score", (0, 1000), 4) == 10
    assert again.other_seconds("m", "split") == 60


def test_reading_and_writing_speeds_are_told_apart_when_the_runs_differ() -> None:
    history = History()
    for read, wrote in ((1000, 50), (200, 400), (3000, 100)):  # 0.01 seconds to read a token and 0.05 to write one
        history.add("m", {"command": "packages", "in": read, "out": wrote, "seconds": read * 0.01 + wrote * 0.05})
    assert history.seconds("m", "split", (500, 100), 1) == pytest.approx(10)


def test_a_broken_history_file_is_read_as_no_history(tmp_path: Path) -> None:
    for text in ("[1]", "{", '{"m": 5}', '{"m": [5]}'):
        path = tmp_path / "history.json"
        path.write_text(text)
        assert History(path).seconds("m", "split", (1, 1), 1) is None
        History(path).add("m", {"command": "split", "in": 1, "out": 1, "seconds": 1})


def test_calls_side_by_side_count_their_time_once() -> None:
    assert open_seconds([(0, 10), (2, 5), (8, 12), (20, 21)]) == 13


@pytest.mark.parametrize(("seconds", "words"), [(0.2, "about a second"), (7.4, "about 7 seconds"), (42, "about 40 seconds"),
                                                (170, "about 3 minutes"), (9000, "about 2.5 hours")])
def test_times_are_said_the_way_people_say_them(seconds: float, words: str) -> None:
    assert duration(seconds) == words


def test_a_forecast_is_rounded_to_two_figures() -> None:
    assert [rounded(count) for count in (0, 57, 1341, 26_432)] == [0, 57, 1300, 26_000]


def test_a_job_that_cannot_fit_is_refused_before_anything_is_sent(tmp_path: Path, capsys) -> None:
    import sys

    meter = _meter(tmp_path, tokens_per_day=1000)
    with spend.metered(meter):
        model = Counted(Fixed(), Usage())
        with pytest.raises(TokenLimitReached, match="Nothing was sent to a model"):
            Forecaster("split", False, False, sys.stdout, sys.stderr).before([Ask(3600, 500)], OneModel(model))
    assert model.model.seen == []


# From the command line, on a shop with candidates and a fake model.

SHOP_FILES = {**SHOP, "seams.toml": '[model]\nprovider = "ollama"\nmodel = "fake"\nbase_url = "http://127.0.0.1:9"\n'}
PROPOSED = json.dumps({"purpose": "Format money.", "who": "Developers building shops."})


@pytest.fixture
def shop(tmp_path: Path, monkeypatch) -> Path:
    for name, text in SHOP_FILES.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def fake(monkeypatch) -> Fixed:
    model = Fixed(PROPOSED)
    monkeypatch.setattr(codeseams.packaging.package_cli, "load_model", lambda _: model)
    monkeypatch.setattr(codeseams.cli, "load_model", lambda _: model)
    return model


def test_estimate_sends_nothing_and_writes_nothing(shop: Path, fake: Fixed, capsys) -> None:
    assert run(["packages", "money", "--estimate"]) is ExitCode.CLEAN
    out = capsys.readouterr().out
    assert out.startswith("Estimate. 1 call to ollama/fake\n") and "Nothing was sent to a model." in out
    assert "not known until this model has answered once" in out
    assert fake.seen == [] and not (shop / ".seams").exists()


def test_the_estimate_gets_closer_after_one_run(shop: Path, fake: Fixed, capsys) -> None:
    assert run(["packages", "money"]) is ExitCode.CLEAN
    assert "This should take about" in capsys.readouterr().err
    assert run(["packages", "money", "--estimate", "--format", "json"]) is ExitCode.CLEAN
    found = json.loads(capsys.readouterr().out)["estimate"]
    assert (found["input_tokens"], found["output_tokens"], found["based_on_runs"]) == (100, 40, 1)
    assert len(fake.seen) == 1


def test_a_command_stopped_by_its_limit_exits_3_and_says_so(shop: Path, fake: Fixed, capsys) -> None:
    assert run(["packages", "money", "--max-tokens", "10", "--format", "json"]) is ExitCode.STOPPED_AT_CAP
    shown = capsys.readouterr()
    assert json.loads(shown.out)["stopped_reason"] == "token_limit" and "(--max-tokens)" in shown.err
    assert fake.seen == []


def test_the_projects_limit_holds_across_runs_and_usage_shows_it(shop: Path, fake: Fixed, capsys) -> None:
    (shop / "seams.toml").write_text(SHOP_FILES["seams.toml"] + "[limits]\ntokens_total = 1000\n")
    assert run(["packages", "money"]) is ExitCode.CLEAN
    assert "860 of 1,000 tokens are left for this codebase." in capsys.readouterr().err
    assert run(["usage", "--json"]) is ExitCode.CLEAN
    record = json.loads(capsys.readouterr().out)
    assert record["all_time"]["tokens"] == record["by_command"]["packages"]["tokens"] == 140
    assert record["by_model"]["ollama/fake"]["calls"] == 1 and record["limits"][0]["used"] == 140
    assert run(["usage"]) is ExitCode.CLEAN
    text = capsys.readouterr().out
    assert "seams packages" in text and "860 of 1,000 tokens left for this codebase" in text


def test_usage_with_nothing_yet_says_how_to_set_a_limit(shop: Path, capsys) -> None:
    assert run(["usage"]) is ExitCode.CLEAN
    out = capsys.readouterr().out
    assert "no tokens on this codebase yet" in out and "tokens_per_day" in out


@pytest.mark.parametrize(("text", "tokens"), [("50000", 50_000), ("50k", 50_000), ("50,000", 50_000), ("2M", 2_000_000)])
def test_token_numbers_read_the_way_people_write_them(text: str, tokens: int) -> None:
    from codeseams.running.held import _tokens

    assert _tokens(text) == tokens


@pytest.mark.parametrize("text", ["", "k", "-5", "1.5k", "lots"])
def test_other_words_for_a_limit_are_refused(shop: Path, text: str) -> None:
    assert run(["packages", f"--max-tokens={text}"]) is ExitCode.TOOL_ERROR


def test_an_estimate_can_never_call_a_model(tmp_path: Path) -> None:
    import sys

    fake = Fixed()
    with forecast.forecasting(Forecaster("split", True, False, sys.stdout, sys.stderr)):
        model = Counted(fake, Usage())
    with pytest.raises(RuntimeError, match="must never call a model"):
        model.complete(ASK)
    assert fake.seen == []


def test_a_linked_project_with_a_link_in_its_seams_folder_is_refused(tmp_path: Path) -> None:
    """Seams writes in .seams, so a link in there could point the writing at any file of the developer's."""
    copy = tmp_path / "copy"
    (copy / ".seams").mkdir(parents=True)
    assert _own_records(copy) == copy
    (copy / ".seams" / "local").symlink_to(tmp_path)
    with pytest.raises(SplitRefused, match="links inside its .seams folder"):
        _own_records(copy)
