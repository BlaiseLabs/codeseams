"""Test seams untangle, the split it keeps or rejects, and the calls, tokens and cost every run of it shows."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from test_first_run import dead, use_servers

import codeseams.cli
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError, find_node
from codeseams.models import ModelTimeout
from codeseams.models import Usage as CallUsage

APP = '''"""Grade numbers."""


def grade(value):
    if value > 10:
        if value > 20:
            return "high"
        return "mid"
    if value < 0:
        return "neg"
    return "low"
'''
SPLIT = '''def grade(value):
    if value > 10:
        return _upper(value)
    return _lower(value)


def _upper(value):
    if value > 20:
        return "high"
    return "mid"


def _lower(value):
    if value < 0:
        return "neg"
    return "low"
'''
TESTS = '''"""Check grade."""
import sys

sys.path.insert(0, ".")
from app import grade

assert [grade(25), grade(15), grade(-1), grade(3)] == ["high", "mid", "neg", "low"]
'''
PRICE = '\n[tool.seams.prices."ollama/gemma3:4b"]\ninput_per_mtok = 2.0\noutput_per_mtok = 4.0\n'
ZERO_CALLS = "This run made 0 model calls, 0 tokens in and 0 out, cost 0."


def _settings(proof: str, extra: str = PRICE) -> str:
    return (f'[tool.seams]\nmax_complexity = 3\n\n[tool.seams.proof]\n{proof}\n\n[tool.seams.model]\n'
            f'provider = "ollama"\nbase_url = "{dead()}"\nmodel = "gemma3:4b"\n{extra}')


TESTED = f"test_command = {json.dumps([sys.executable, 'tests/test_app.py'])}"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    """A small Python project whose grade function is over a complexity budget of 3, with a test that runs it."""
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "app.py").write_text(APP)
    (root / "tests" / "test_app.py").write_text(TESTS)
    (root / "pyproject.toml").write_text(_settings(TESTED))
    monkeypatch.chdir(root)
    use_servers(monkeypatch, dead(), dead())
    return root


class Scripted:
    """A stub model that gives its answers in order, reporting 10 tokens in and 5 out per call as a cloud API does."""

    def __init__(self, answers: list[object], prompts: list[str]) -> None:
        self.answers, self.prompts, self.name = answers, prompts, "stub:gemma3:4b"
        self.last_usage = CallUsage()

    def complete(self, messages: list[dict[str, str]], **_: object) -> str:
        self.prompts.append(messages[-1]["content"])
        self.last_usage = CallUsage(10, 5)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _answer(code: str) -> str:
    return json.dumps({"code": code})


@pytest.fixture
def script(monkeypatch):
    """Return a function that sets the stub's answers and gives back the list of prompts it was sent."""
    def set_answers(*answers: object) -> list[str]:
        prompts: list[str] = []
        monkeypatch.setattr(codeseams.cli, "load_model", lambda config: Scripted(list(answers), prompts))
        return prompts
    return set_answers


def _usage(calls: int) -> dict[str, object]:
    return {"calls": calls, "input_tokens": 10 * calls, "output_tokens": 5 * calls, "tokens_estimated": False,
            "cost_usd": round(calls * (10 * 2.0 + 5 * 4.0) / 1e6, 6)}


# A split within budget, with the tests passing, is kept and exits 0. Its usage is in the JSON and the terminal.


def test_a_split_within_budget_is_kept_and_reports_its_usage_in_json(repo, script, capsys) -> None:
    script(_answer(SPLIT))
    assert run(["untangle", "app.py:grade", "--json"]) is ExitCode.CLEAN
    report = json.loads(capsys.readouterr().out)
    assert report["accepted"] is True and report["usage"] == _usage(1)
    assert [entry["step"] for entry in report["models"]] == ["plan"]
    assert report["models"][0]["usage"] == report["usage"]
    assert {item["name"] for item in report["functions"]} == {"grade", "_upper", "_lower"}
    assert (repo / "app.py").read_text() == APP.replace(APP[APP.index("def grade"):], SPLIT)


def test_the_terminal_says_the_same_calls_tokens_and_cost(repo, script, capsys) -> None:
    script(_answer(SPLIT))
    assert run(["untangle", "grade"]) is ExitCode.CLEAN
    lines = capsys.readouterr().out.splitlines()
    assert "This run made 1 model call, 10 tokens in and 5 out, cost $0.0000." in lines
    assert "The plan model served 1 model call, 10 tokens in and 5 out, cost $0.0000." in lines
    assert "Model ollama/gemma3:4b (plan)" in lines
    assert any(line.startswith("Untangled app.py:grade on attempt 1.") for line in lines)


# Rejections. Each names the function and the check with its numbers, and feeds the next attempt.


def test_three_rejections_leave_the_file_byte_identical_and_count_every_call(repo, script, capsys) -> None:
    before = (repo / "app.py").read_bytes()
    broken = SPLIT.replace('return "low"', 'return "LOW"')
    prompts = script(_answer(APP[APP.index("def grade"):]), _answer(broken), "no json here")
    assert run(["untangle", "app.py:grade", "--json"]) is ExitCode.PROBLEMS_FOUND
    report = json.loads(capsys.readouterr().out)
    assert (repo / "app.py").read_bytes() == before
    assert report["accepted"] is False and report["usage"] == _usage(3)
    reasons = [attempt["reasons"] for attempt in report["attempts"]]
    assert reasons[0] == ["grade has complexity 4, limit 3"]
    assert reasons[1][0].startswith("The tests failed after the split (exited 1")
    assert reasons[2] == ["The answer could not be used. The answer is not a JSON object"]
    assert "Attempt 1 was rejected. grade has complexity 4, limit 3." in prompts[1]
    assert "Attempt 2 was rejected. The tests failed" in prompts[2]
    # Usage figures stay on this machine. No request carries the calls, tokens or cost.
    assert not any(word in prompt for prompt in prompts for word in ("tokens", "cost", "model call", "usage"))


def test_a_rejected_run_says_why_and_its_usage_in_the_terminal(repo, script, capsys) -> None:
    script(*[_answer(APP[APP.index("def grade"):])] * 3)
    assert run(["untangle", "app.py:grade"]) is ExitCode.PROBLEMS_FOUND
    lines = capsys.readouterr().out.splitlines()
    assert "Attempt 3 was rejected. grade has complexity 4, limit 3." in lines
    assert "app.py:grade stays as it was. All 3 attempts were rejected and no file changed." in lines
    assert "This run made 3 model calls, 30 tokens in and 15 out, cost $0.0001." in lines


def test_a_long_helper_and_a_lost_function_are_rejected_with_their_numbers(repo, script, capsys) -> None:
    long_helper = SPLIT + "\n\ndef _padding():\n" + "    x = 1\n" * 45 + "    return x\n"
    script(_answer(long_helper), _answer(SPLIT.replace("def grade", "def graded")), _answer(SPLIT))
    assert run(["untangle", "app.py:grade", "--json"]) is ExitCode.CLEAN
    report = json.loads(capsys.readouterr().out)
    assert report["attempts"][0]["reasons"] == ["_padding has 47 lines, limit 40"]
    assert report["attempts"][1]["reasons"][0] == "The proposal has no function named grade, so its callers would break"
    assert report["attempts"][2]["accepted"] is True and report["usage"]["calls"] == 3


def test_changed_output_is_rejected_when_only_an_output_command_covers_the_function(repo, script, capsys) -> None:
    output = [sys.executable, "-c", "import app; print(app.grade(-4))"]
    (repo / "pyproject.toml").write_text(_settings(f"output_commands = [{json.dumps(output)}]"))
    (repo / "tests" / "test_app.py").unlink()
    before = (repo / "app.py").read_bytes()
    script(*[_answer(SPLIT.replace('"neg"', '"negative"'))] * 3)
    assert run(["untangle", "app.py:grade", "--json"]) is ExitCode.PROBLEMS_FOUND
    report = json.loads(capsys.readouterr().out)
    assert report["attempts"][0]["reasons"][0].startswith("The output changed.")
    assert (repo / "app.py").read_bytes() == before


# Runs with no model call show 0 calls, 0 tokens and 0 cost.


def test_a_function_no_test_covers_is_refused_before_any_model_call(repo, script, capsys) -> None:
    (repo / "tests" / "test_app.py").write_text('"""No test here."""\n')
    prompts = script(_answer(SPLIT))
    assert run(["untangle", "app.py:grade"]) is ExitCode.TOOL_ERROR
    err = capsys.readouterr().err
    assert prompts == [] and "No test names grade" in err and "--no-tests-ok" in err
    assert ZERO_CALLS in err.splitlines()


def test_no_tests_ok_lets_the_split_go_ahead_on_the_budget_alone(repo, script, capsys) -> None:
    (repo / "pyproject.toml").write_text(_settings("timeout = 60"))
    script(_answer(SPLIT))
    assert run(["untangle", "app.py:grade", "--no-tests-ok", "--json"]) is ExitCode.CLEAN
    assert json.loads(capsys.readouterr().out)["usage"] == _usage(1)


def test_an_unknown_function_stops_with_zero_usage(repo, script, capsys) -> None:
    assert run(["untangle", "app.py:nothing"]) is ExitCode.TOOL_ERROR
    err = capsys.readouterr().err
    assert "app.py has no function named nothing." in err and ZERO_CALLS in err.splitlines()


def test_no_model_stops_with_zero_usage(repo, capsys) -> None:
    (repo / "pyproject.toml").write_text(f"[tool.seams.proof]\n{TESTED}\n")
    assert run(["untangle", "app.py:grade"]) is ExitCode.TOOL_ERROR
    err = capsys.readouterr().err
    assert "seams untangle needs a model" in err and ZERO_CALLS in err.splitlines()


def test_failing_tests_before_the_change_refuse_with_no_call(repo, script, capsys) -> None:
    (repo / "tests" / "test_app.py").write_text(TESTS + "\nassert grade.__name__ == 'grade'\nraise SystemExit(3)\n")
    prompts = script(_answer(SPLIT))
    assert run(["untangle", "app.py:grade"]) is ExitCode.TOOL_ERROR
    err = capsys.readouterr().err
    assert prompts == [] and "The tests fail before any change" in err and ZERO_CALLS in err.splitlines()


def test_a_model_that_gives_no_answer_stops_with_its_call_counted(repo, script, capsys) -> None:
    before = (repo / "app.py").read_bytes()
    script(ModelTimeout("Model request timed out after 120 seconds"))
    assert run(["untangle", "app.py:grade"]) is ExitCode.TOOL_ERROR
    err = capsys.readouterr().err
    assert "No file was changed." in err
    assert "This run made 1 model call, 0 tokens in and 0 out, cost $0.0000." in err.splitlines()
    assert (repo / "app.py").read_bytes() == before


# Prices. A model with no price shows cost unpriced and null.


def test_an_unpriced_local_model_shows_cost_unpriced_and_null(repo, script, capsys) -> None:
    (repo / "pyproject.toml").write_text(_settings(TESTED, extra=""))
    script(_answer(SPLIT))
    assert run(["untangle", "app.py:grade", "--json"]) is ExitCode.CLEAN
    assert json.loads(capsys.readouterr().out)["usage"]["cost_usd"] is None
    (repo / "app.py").write_text(APP)
    script(_answer(SPLIT))
    assert run(["untangle", "app.py:grade"]) is ExitCode.CLEAN
    assert "This run made 1 model call, 10 tokens in and 5 out, cost unpriced." in capsys.readouterr().out


# One language. A Python target never starts Node, even beside TypeScript files.


def test_a_python_target_never_starts_node(repo, script, capsys, monkeypatch) -> None:
    (repo / "web.ts").write_text("// Show a view.\nexport function grade(v: number): number {\n  return v;\n}\n")
    monkeypatch.setenv("SEAMS_NODE", str(repo / "no-node-here"))
    script(_answer(SPLIT))
    assert run(["untangle", "grade", "--json"]) is ExitCode.CLEAN, capsys.readouterr().err
    assert json.loads(capsys.readouterr().out)["function"] == "app.py:grade"


# JavaScript. The same split and usage for a JS file, measured by the Node helper.

JS_APP = """// Grade numbers.
function grade(value) {
  if (value > 10) {
    if (value > 20) {
      return "high";
    }
    return "mid";
  }
  if (value < 0) {
    return "neg";
  }
  return "low";
}

module.exports = { grade };
"""
JS_SPLIT = """function grade(value) {
  return value > 10 ? upper(value) : lower(value);
}

function upper(value) {
  return value > 20 ? "high" : "mid";
}

function lower(value) {
  return value < 0 ? "neg" : "low";
}
"""


def _node() -> str:
    try:
        return find_node()
    except HelperError:
        pytest.skip("Node is not installed.")


def test_a_javascript_split_is_kept_and_reports_its_usage(repo, script, capsys) -> None:
    node = _node()
    (repo / "app.py").unlink()
    (repo / "grade.js").write_text(JS_APP)
    output = [node, "-e", "const {grade} = require('./grade.js'); console.log([25, 15, -1, 3].map(grade).join())"]
    (repo / "pyproject.toml").write_text(_settings(f"output_commands = [{json.dumps(output)}]"))
    script(_answer(JS_SPLIT.replace('"neg"', '"negative"')), _answer(JS_SPLIT))
    assert run(["untangle", "grade.js:grade", "--json"]) is ExitCode.CLEAN, capsys.readouterr().err
    report = json.loads(capsys.readouterr().out)
    assert report["usage"] == _usage(2)
    assert report["attempts"][0]["reasons"][0].startswith("The output changed.")
    assert {item["name"] for item in report["functions"]} == {"grade", "upper", "lower"}
    assert "upper(value)" in (repo / "grade.js").read_text()
