"""Test that --max-cost stops a run before any model call whose worst case could take it over the cap."""

from __future__ import annotations

import hashlib
import json
import math
import sys
import threading
import time
from pathlib import Path

import pytest
import test_packages
import test_score_js
import test_untangle
from test_apply import _apply, _fixture_repo, _state, git_identity  # noqa: F401 - the fixture gives git a name
from test_first_run import dead, scored_repo, use_servers
from test_plan_guess_models import Logged

import codeseams.cli
import codeseams.model_commands.models_cli
from codeseams.model_rules import cost_cap
from codeseams.cli import run
from codeseams.model_rules.cost_cap import CostCap, CostCapReached, max_cost, worst_case
from codeseams.exits import ExitCode
from codeseams.model_rules.model_calls import in_order
from codeseams.models import Usage as CallUsage
from codeseams.model_rules.prices import Price
from codeseams.scoring.score import GUESS_MAX_TOKENS
from codeseams.model_rules.usage import Counted, Usage

# Free input and $1,000 per million output tokens, so a call's worst case is its max_tokens times $0.001.
DEAR = '\n[tool.seams.prices."ollama/gemma3:4b"]\ninput_per_mtok = 0.0\noutput_per_mtok = 1000.0\n'
OLLAMA = '[tool.seams.model]\nprovider = "ollama"\nbase_url = "{url}"\nmodel = "gemma3:4b"\n'


class Priced:
    """A fake priced model. Every call reports 1,000 tokens in and 500 out, and the calls it got are counted."""

    name = "fake"

    def __init__(self, pause: float = 0.0) -> None:
        self.calls, self.pause, self.last_usage = 0, pause, CallUsage()
        self._lock = threading.Lock()

    def complete(self, messages, **_: object) -> str:
        with self._lock:
            self.calls += 1
        time.sleep(self.pause)
        self.last_usage = CallUsage(1000, 500)
        return "{}"


def _capped(model: Priced, limit: float, price: Price) -> tuple[Counted, CostCap]:
    cap = CostCap(limit, Usage())
    with cost_cap.capped(cap):
        counted = Counted(model, Usage(), price)
    return counted, cap


# 3,000 characters are 1,000 prompt tokens at 3 characters a token.
PROMPT = [{"role": "user", "content": "x" * 3000}]
ONE_TWO = Price(1.0, 2.0)  # $1 per million input tokens and $2 per million output tokens


# Criterion 1. The worst case is the call's input tokens plus its max_tokens at the model's price.


def test_the_worst_case_is_the_prompt_tokens_plus_max_tokens_at_the_price() -> None:
    assert worst_case(PROMPT, {"max_tokens": 1000}, ONE_TWO) == pytest.approx((1000 * 1 + 1000 * 2) / 1e6)
    # 3,001 characters round up to 1,001 tokens, and a call with no max_tokens may answer with 1,024.
    assert worst_case([{"content": "x" * 3001}], {}, ONE_TWO) == pytest.approx((1001 + 1024 * 2) / 1e6)
    schema = {"type": "object"}
    with_schema = math.ceil((3000 + len(json.dumps(schema))) / 3)
    assert worst_case(PROMPT, {"max_tokens": 10, "schema": schema}, ONE_TWO) == pytest.approx(
        (with_schema + 20) / 1e6)


# Criterion 5. A fake priced model stops at the cap, at exactly the call the arithmetic says.


def test_a_fake_priced_model_gets_exactly_the_calls_that_fit_under_the_cap() -> None:
    model = Priced()
    counted, cap = _capped(model, 0.007, ONE_TWO)
    # Each call's worst case is $0.003 and each really costs $0.002, so the totals before the calls are
    # 0, 0.002, 0.004 and 0.006. The third reaches 0.007, equal to the cap, which is allowed. The fourth would go over.
    for _ in range(3):
        counted.complete(PROMPT, max_tokens=1000)
    with pytest.raises(CostCapReached) as stopped:
        counted.complete(PROMPT, max_tokens=1000)
    assert model.calls == 3 and cap.calls == 3
    assert cap.spent == pytest.approx(0.006) and cap.spent <= cap.limit
    assert stopped.value.worst == pytest.approx(0.003) and stopped.value.spent == pytest.approx(0.006)
    assert "over --max-cost $0.0070" in str(stopped.value)
    assert counted.usage.calls == 3 and cap.tally.as_json()["cost_usd"] == pytest.approx(0.006)


def test_a_cap_of_zero_stops_before_the_first_priced_call_and_a_free_model_still_runs() -> None:
    model = Priced()
    counted, _ = _capped(model, 0.0, ONE_TWO)
    with pytest.raises(CostCapReached):
        counted.complete(PROMPT)
    free, _ = _capped(model, 0.0, Price(0.0, 0.0))
    free.complete(PROMPT)
    assert model.calls == 1


def test_calls_running_at_once_hold_their_worst_case_so_the_cap_is_never_passed() -> None:
    model = Priced(pause=0.05)
    counted, cap = _capped(model, 0.006, ONE_TWO)  # room for two worst cases of $0.003 at once
    answers = []
    work = in_order(lambda _: counted.complete(PROMPT, max_tokens=1000), list(range(8)), 4)
    with pytest.raises(CostCapReached), work as pending:
        for item in pending:
            answers.append(item.result())
    assert model.calls == 2 and len(answers) == 2
    assert cap.spent == pytest.approx(0.004) and cap.held == 0


def test_a_failed_call_lets_go_of_its_hold_and_costs_nothing() -> None:
    class Failing(Priced):
        def complete(self, messages, **_: object) -> str:
            raise TimeoutError("no answer")

    counted, cap = _capped(Failing(), 0.003, ONE_TWO)
    for _ in range(3):
        with pytest.raises(TimeoutError):
            counted.complete(PROMPT, max_tokens=1000)
    assert cap.held == 0 and cap.spent == 0 and cap.calls == 3


def test_a_model_made_outside_a_capped_run_is_not_held() -> None:
    counted = Counted(Priced(), Usage(), ONE_TWO)
    assert counted.cap is None and cost_cap.active() is None


# The command line. A stopped run exits 3, says why on stderr, and its JSON says stopped_reason max_cost.


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    """The Python shop fixture as the working folder, with no local model server to find."""
    root = scored_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    use_servers(monkeypatch, dead(), dead())
    return root


class _Reporting(Logged):
    """The logging stub, reporting 10 tokens in and 5 out per call as a cloud provider would."""

    def complete(self, messages, **options: object) -> str:
        self.last_usage = CallUsage(10, 5)
        return super().complete(messages, **options)


@pytest.fixture
def stub(monkeypatch) -> list[tuple[str, str]]:
    """Build every model through the reporting stub and return the log of its calls."""
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(codeseams.cli, "load_model", lambda config: _Reporting(config, calls))
    monkeypatch.setattr(codeseams.model_commands.models_cli, "load_model", lambda config: _Reporting(config, calls))
    return calls


def _run(arguments: list[str], capsys) -> tuple[ExitCode, str, str]:
    code = run(arguments)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_models_test_stops_at_the_cap_with_exit_3_and_max_cost_in_json(repo, stub, capsys) -> None:
    (repo / "pyproject.toml").write_text(OLLAMA.format(url=dead()) + DEAR)
    # A guess may answer with 300 tokens, a worst case of $0.30, and really costs 5 tokens, $0.005. With room for
    # the worst case plus 3 real calls, calls 1 to 4 start at $0, $0.005, $0.010 and $0.015 and the fifth would pass.
    cap = GUESS_MAX_TOKENS * 0.001 + 3 * 0.005
    code, out, err = _run(["models", "test", "--format", "json", "--max-cost", str(cap)], capsys)
    assert code is ExitCode.STOPPED_AT_CAP == 3
    report = json.loads(out)
    assert report["stopped_reason"] == "max_cost" and report["max_cost_usd"] == pytest.approx(cap)
    assert len(stub) == 4 == report["usage"]["calls"]
    assert report["usage"]["cost_usd"] == pytest.approx(0.02) and report["spent_usd"] == pytest.approx(0.02)
    assert report["spent_usd"] + report["next_call_worst_usd"] > cap >= report["spent_usd"]
    assert err.startswith("Stopped at the cost cap. The next model call could cost up to $0.3000")
    assert "This run spent $0.0200 on 4 model calls and made no more." in err
    assert not (repo / ".seams" / "models.json").exists()  # a stopped test stores no mark


def test_score_with_a_cap_of_zero_makes_no_call_and_says_why_in_text_and_json(repo, stub, capsys) -> None:
    (repo / "pyproject.toml").write_text(OLLAMA.format(url=dead()) + DEAR)
    code, out, err = _run(["score", "--seed", "1", "--max-cost", "0"], capsys)
    assert code is ExitCode.STOPPED_AT_CAP and stub == [] and out == ""
    assert "Stopped at the cost cap." in err and "over --max-cost $0.0000" in err
    code, out, _ = _run(["score", "--seed", "1", "--max-cost", "0", "--format", "json"], capsys)
    assert code is ExitCode.STOPPED_AT_CAP and stub == []
    report = json.loads(out)
    assert report["stopped_reason"] == "max_cost" and report["usage"]["calls"] == 0


@pytest.mark.parametrize("command", [["plan", "--json"], ["baseline", "--format", "json"]])
def test_every_model_command_takes_the_cap(repo, stub, capsys, command) -> None:
    (repo / "pyproject.toml").write_text(OLLAMA.format(url=dead()) + DEAR)
    code, out, _ = _run([*command, "--max-cost", "0"], capsys)
    assert code is ExitCode.STOPPED_AT_CAP and stub == []
    assert json.loads(out)["stopped_reason"] == "max_cost"


def test_packages_stops_at_the_cap_before_asking_a_command_model_for_a_use(tmp_path, monkeypatch, capsys) -> None:
    script = "import json; print(json.dumps({'use': 'Work out the area of a room.'}))"
    files = test_packages._with_model(script)
    price = f'[tool.seams.prices."command/{Path(sys.executable).name}"]\ninput_per_mtok = 0.0\noutput_per_mtok = 1.0\n'
    files["pyproject.toml"] += f"\n{price}"
    test_packages._write(tmp_path, files)
    code, out, err = test_packages._packages(tmp_path, monkeypatch, capsys, "--format", "json", "--max-cost", "0")
    assert code is ExitCode.STOPPED_AT_CAP, err
    assert json.loads(out)["stopped_reason"] == "max_cost" and json.loads(out)["usage"]["calls"] == 0
    code, out, err = test_packages._packages(tmp_path, monkeypatch, capsys, "--format", "json", "--max-cost", "1")
    assert code is ExitCode.CLEAN, err
    assert json.loads(out)["usage"]["calls"] == 1


def test_a_cap_the_run_stays_under_changes_nothing(repo, stub, capsys) -> None:
    (repo / "pyproject.toml").write_text(OLLAMA.format(url=dead()) + DEAR)
    code, out, err = _run(["models", "test", "--format", "json", "--max-cost", "1000"], capsys)
    assert code is ExitCode.CLEAN, err
    report = json.loads(out)
    assert "stopped_reason" not in report and report["usage"]["calls"] == len(stub) == 60


# Criterion 4. A negative or non-number value exits 2 before any model call.


@pytest.mark.parametrize("value", ["-1", "-0.01", "abc", "nan", "inf", "-inf", "", "$5", "5 USD"])
def test_a_negative_or_non_number_cap_exits_2_before_any_call(repo, stub, capsys, value) -> None:
    (repo / "pyproject.toml").write_text(OLLAMA.format(url=dead()) + DEAR)
    code, out, err = _run(["score", f"--max-cost={value}"], capsys)
    assert code is ExitCode.TOOL_ERROR and stub == [] and out == ""
    assert "--max-cost" in err and "not a number of US dollars of 0 or more" in err


@pytest.mark.parametrize(("text", "value"), [("0", 0.0), ("0.50", 0.5), ("1e2", 100.0), ("-0", 0.0), (" 2 ", 2.0)])
def test_plain_numbers_of_zero_or_more_are_taken(text, value) -> None:
    assert max_cost(text) == value


def test_a_model_with_no_price_under_a_cap_exits_2_before_any_call(repo, stub, capsys) -> None:
    (repo / "pyproject.toml").write_text(OLLAMA.format(url=dead()))
    code, out, err = _run(["score", "--max-cost", "1"], capsys)
    assert code is ExitCode.TOOL_ERROR and stub == [] and out == ""
    assert 'Set one in [tool.seams.prices."ollama/gemma3:4b"]' in err and "No model was called." in err


def test_a_command_model_is_priced_by_its_program_name(repo, capsys) -> None:
    fake = Path(test_untangle.__file__).parent / "fixtures" / "fake_command_model.py"
    argv = json.dumps([str(fake.with_name("fake-model")), str(fake)])
    price = '\n[tool.seams.prices."command/fake-model"]\ninput_per_mtok = 0.0\noutput_per_mtok = 1000.0\n'
    (repo / "pyproject.toml").write_text(f'[tool.seams.model]\nprovider = "command"\nargv = {argv}\n{price}')
    code, out, err = _run(["models", "test", "--format", "json", "--max-cost", "0"], capsys)
    assert code is ExitCode.STOPPED_AT_CAP, err
    assert json.loads(out)["usage"]["calls"] == 0


# Criterion 3. A cap stop during untangle or apply leaves the working tree as it was at the start.


def _hashes(root: Path) -> dict[str, str]:
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(root.rglob("*")) if path.is_file() and "__pycache__" not in path.parts}


class _Costly(test_untangle.Scripted):
    """The untangle stub, reporting 5,000 tokens in and 1,000 out per call, $0.014 at $2 and $4 per million."""

    def complete(self, messages, **options: object) -> str:
        answer = super().complete(messages, **options)
        self.last_usage = CallUsage(5000, 1000)
        return answer


def test_a_cap_stop_in_untangle_leaves_every_file_as_it_was(tmp_path, monkeypatch, capsys) -> None:
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "app.py").write_text(test_untangle.APP)
    (root / "tests" / "test_app.py").write_text(test_untangle.TESTS)
    monkeypatch.chdir(root)
    use_servers(monkeypatch, dead(), dead())
    (root / "pyproject.toml").write_text(test_untangle._settings(test_untangle.TESTED))
    prompts: list[str] = []
    # The first proposal fails its tests and is put back. The second call's worst case, 4,096 tokens out at $4 per
    # million plus its prompt, is about $0.017, so after the $0.014 already spent it could pass a cap of $0.02.
    broken = test_untangle.SPLIT.replace('return "low"', 'return "LOW"')
    answers = [test_untangle._answer(broken), test_untangle._answer(test_untangle.SPLIT)]
    monkeypatch.setattr(codeseams.cli, "load_model", lambda config: _Costly(answers, prompts))
    before = _hashes(root)
    code, out, err = _run(["untangle", "app.py:grade", "--json", "--max-cost", "0.02"], capsys)
    assert code is ExitCode.STOPPED_AT_CAP, err
    assert len(prompts) == 1
    assert {name: made for name, made in _hashes(root).items() if not name.startswith(".seams/local/")} == before
    assert "Every file is as it was at the start." in err
    report = json.loads(out)
    assert report["stopped_reason"] == "max_cost" and report["usage"]["calls"] == 1
    assert report["usage"]["cost_usd"] == pytest.approx(0.014)


def test_apply_calls_no_model_so_a_cap_never_stops_it(tmp_path, monkeypatch, capsys) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("seams apply must not call a model")

    monkeypatch.setattr(codeseams.cli, "load_model", refuse)
    root = _fixture_repo(tmp_path)
    code, out, err = _apply(root, monkeypatch, capsys, "--max-cost", "0")
    assert code is ExitCode.CLEAN, err
    assert "Model calls: 0. Tokens: 0. Cost: 0." in out


def test_apply_with_a_bad_cap_exits_2_and_leaves_the_repo_as_it_was(tmp_path, monkeypatch, capsys) -> None:
    root = _fixture_repo(tmp_path)
    before = _state(root)
    code, _, err = _apply(root, monkeypatch, capsys, "--max-cost", "-5")
    assert code is ExitCode.TOOL_ERROR and _state(root) == before
    assert any("--max-cost" in line for line in err)


# JavaScript and TypeScript. The same cap holds a score of a JS and TS project.

STUB_PRICE = '[prices."stub/stub-1"]\ninput_per_mtok = 0.0\noutput_per_mtok = 1000.0\n'


def _js_score(project: Path, monkeypatch, capsys, *arguments: str) -> tuple[ExitCode, str, str, list[str]]:
    model = test_score_js.Stub()
    monkeypatch.chdir(project)
    (project / "seams.toml").write_text(STUB_PRICE)
    table = {"provider": "stub", "model": "stub-1"}
    monkeypatch.setattr(codeseams.cli, "_model_configs", lambda _settings, _output: {"plan": table, "guess": table})
    monkeypatch.setattr(codeseams.cli, "load_model", lambda _config: model)
    code, out, err = _run(["score", "--seed", "3", "--format", "json", *arguments], capsys)
    return code, out, err, model.prompts


def test_a_js_and_ts_score_stops_at_the_cap_before_any_call(tmp_path, monkeypatch, capsys) -> None:
    test_score_js._node_or_skip()
    project = tmp_path / "shop"
    test_score_js._write(project, test_score_js.PROJECT)
    code, out, err, prompts = _js_score(project, monkeypatch, capsys, "--max-cost", "0")
    assert code is ExitCode.STOPPED_AT_CAP, err
    assert prompts == [] and json.loads(out)["stopped_reason"] == "max_cost"
    code, out, err, prompts = _js_score(project, monkeypatch, capsys, "--max-cost", "100")
    assert code is ExitCode.CLEAN, err
    assert "stopped_reason" not in json.loads(out) and prompts
