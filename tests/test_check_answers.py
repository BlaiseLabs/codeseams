"""Test that every model answer is checked, retried once with the error, and left out or stopped on as it should be."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from model_servers import FIXTURES, fake

import codeseams.cli
import codeseams.model_commands.models_cli
from codeseams.scoring.answer_rules import GUESS_SCHEMA, ModelStopped, guess_check
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.models import ModelError, ModelTimeout, UnusableAnswer, ask_json, load
from codeseams.models.answer_check import EMPTY, NOT_JSON, retry_message
from codeseams.scoring.score import ScoreError, SourceFile, guess_all
from codeseams.model_rules.usage import Counted, Usage

GOOD = '{"files": [1]}'
PROSE = "I would open the main module first and then look around."
MISSING = '{"files": ["shop/no_such_file.py"]}'
MISSING_ERROR = 'The file "shop/no_such_file.py" does not exist in the repository\'s file list.'
TIMEOUT = ModelTimeout("model request timed out after 120 seconds")
COMMAND_MODEL = '[tool.seams.model]\nprovider = "command"\nargv = ["fake-model"]\n'


class Scripted:
    """A fake model. Question writing works like the fake command model, and guess k gets the answers script[k].

    Each entry is one answer per call, the first call and then the retry. A guess with no entry is answered well.
    An exception in the list is raised instead of answering.
    """

    def __init__(self, script: dict[int, list[object]] | None = None, name: str = "fake") -> None:
        self.script, self.name = script or {}, name
        self.guesses: list[list[dict[str, str]]] = []
        self.index, self.plans = -1, 0

    def complete(self, messages: list[dict[str, str]], **_: object) -> str:
        prompt = messages[0]["content"]
        if "\nDEFINITIONS\n" in prompt:
            self.plans += 1
            return fake.plan_answer(prompt, 1000000)
        retry = len(messages) > 1
        self.index += 0 if retry else 1
        self.guesses.append(messages)
        answer = self.script.get(self.index, [GOOD, GOOD])[1 if retry else 0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def _files(paths: list[str]) -> list[SourceFile]:
    return [SourceFile(path, 10, f"Holds {path}.", ("main",), "") for path in paths]


def _questions(count: int, answer_file: str) -> list[dict[str, str]]:
    return [{"id": f"q{number}", "question": f"Where is part {number} handled?", "answer_file": answer_file}
            for number in range(1, count + 1)]


PY_FILES = ["shop/cart.py", "shop/orders.py", "shop/pay.py"]
TS_FILES = ["src/cart.ts", "src/orders.ts", "index.ts"]


# Criterion 1. The answer parses, matches the schema, and every path is a file in the repository. Empty fails.


@pytest.mark.parametrize("paths", [PY_FILES, TS_FILES], ids=["python", "typescript"])
@pytest.mark.parametrize(("answer", "error"), [
    ("", EMPTY),
    ("   \n", EMPTY),
    (PROSE, NOT_JSON),
    ('{"files": [1', NOT_JSON),
    ("{}", 'The answer has no "files" key.'),
    ('{"files": "1"}', 'The "files" value must be a list.'),
    ('{"files": []}', 'The "files" value must hold at least 1 item.'),
    ('{"files": [true]}', 'Item 1 of the "files" value must be a whole number or text.'),
    ('{"files": [9]}', "File number 9 is not in the list, which runs from 1 to 3."),
    ('{"files": [1, "/etc/passwd"]}', 'The path "/etc/passwd" is not inside the repository.'),
    ('{"files": ["../outside.py"]}', 'The path "../outside.py" is not inside the repository.'),
    ('{"files": ["C:/code/a.py"]}', 'The path "C:/code/a.py" is not inside the repository.'),
    ('{"files": ["no/such.py"]}', 'The file "no/such.py" does not exist in the repository\'s file list.'),
])
def test_each_failed_check_gives_its_exact_error(paths: list[str], answer: str, error: str) -> None:
    model = Scripted({0: [answer, answer]})
    with pytest.raises(UnusableAnswer) as caught:
        ask_json(model, [{"role": "user", "content": "QUESTION"}], expect=GUESS_SCHEMA, check=guess_check(paths))
    assert caught.value.error == error and caught.value.calls == 2
    assert len(model.guesses) == 2


@pytest.mark.parametrize("paths", [PY_FILES, TS_FILES], ids=["python", "typescript"])
def test_listed_paths_and_numbers_pass(paths: list[str]) -> None:
    answer = json.dumps({"files": [2, "3", paths[0], "./" + paths[1]]})
    model = Scripted({0: [answer]})
    assert ask_json(model, [{"role": "user", "content": "Q"}], expect=GUESS_SCHEMA, check=guess_check(paths)) == \
        json.loads(answer)
    assert len(model.guesses) == 1


# Criterion 2. The retry holds the original question and the exact check error, and there are at most 2 calls.


def test_the_retry_holds_the_question_and_the_exact_error_and_there_is_no_third_call() -> None:
    model = Scripted({0: [MISSING, PROSE, GOOD]})
    question = [{"role": "user", "content": "FILES\n1 shop/cart.py\nQUESTION\nWhere are carts kept?"}]
    with pytest.raises(UnusableAnswer) as caught:
        ask_json(model, question, expect=GUESS_SCHEMA, check=guess_check(PY_FILES))
    first, retry = model.guesses
    assert first == question
    assert retry[0] == question[0] and len(retry) == 2
    assert MISSING_ERROR in retry[1]["content"] and retry[1]["content"] == retry_message(MISSING_ERROR)
    assert caught.value.error == NOT_JSON  # the last error, not the first


def test_a_timeout_is_raised_after_one_call_and_never_retried() -> None:
    model = Scripted({0: [TIMEOUT, GOOD]})
    with pytest.raises(ModelTimeout):
        ask_json(model, [{"role": "user", "content": "Q"}], expect=GUESS_SCHEMA, check=guess_check(PY_FILES))
    assert len(model.guesses) == 1


# Criterion 3. A question that fails twice is left out, and more than 20% unusable stops the run. 2 of 10 passes.


def test_two_of_ten_unusable_are_left_out_and_three_of_ten_stop_the_run() -> None:
    files = _files(PY_FILES)
    counted = Counted(Scripted({1: [PROSE, PROSE], 4: [MISSING, MISSING]}), Usage())
    results = guess_all(counted, _questions(10, "shop/cart.py"), files)
    assert [item["id"] for item in results if item["unusable"]] == ["q2", "q5"]
    assert counted.usage.calls == 12

    counted = Counted(Scripted({1: [PROSE, PROSE], 4: [MISSING, MISSING], 7: ["", ""]}), Usage())
    with pytest.raises(ScoreError, match="no usable answer for 3 of 10 questions, more than 20%") as caught:
        guess_all(counted, _questions(10, "shop/cart.py"), files)
    assert caught.value.unusable[-1] == {"id": "q8", "error": EMPTY}
    assert counted.usage.calls == 11  # it stops at q8, 8 first calls and 3 retries


def test_a_provider_error_stops_the_guesses_naming_question_kind_and_model() -> None:
    counted = Counted(Scripted({2: [ModelError("OpenAI-compatible model request failed with HTTP 500")]}), Usage())
    counted.label = "openai_compatible/qwen3-4b"
    with pytest.raises(ModelStopped) as caught:
        guess_all(counted, _questions(10, "shop/cart.py"), _files(PY_FILES))
    assert caught.value.kind == "provider error" and caught.value.question == "question q3"
    assert str(caught.value).startswith("The guess model openai_compatible/qwen3-4b gave no answer to question q3, "
                                        "a provider error. OpenAI-compatible model request failed with HTTP 500.")
    assert counted.usage.calls == 3


# Criteria 4, 5 and 6 through seams score. The fake model replaces the configured one, so nothing leaves the test.


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The Python shop fixture with a command model set, which the tests swap for a scripted one."""
    import shutil

    root = tmp_path / "shop"
    shutil.copytree(FIXTURES / "alone_py", root, ignore=shutil.ignore_patterns("seams.toml"))
    pyproject = root / "pyproject.toml"
    pyproject.write_text((pyproject.read_text() if pyproject.exists() else "") + "\n" + COMMAND_MODEL)
    monkeypatch.chdir(root)
    return root


def _score(monkeypatch: pytest.MonkeyPatch, capsys, model: Scripted, *extra: str) -> tuple[int, str, str]:
    monkeypatch.setattr(codeseams.cli, "load_model", lambda config: model)
    # Saved questions stay, but every scripted model shares one name, so drop the saved guesses and ask it each one.
    (Path.cwd() / ".seams" / "guesses.json").unlink(missing_ok=True)
    code = run(["score", "--seed", "1", *extra])
    out, err = capsys.readouterr()
    return code, out, err


def _held_out(monkeypatch, capsys) -> list[str]:
    """Run once with good answers and return the held-out question ids in the order they are guessed."""
    code, out, _ = _score(monkeypatch, capsys, Scripted(), "--format", "json")
    assert code is ExitCode.CLEAN
    return [item["id"] for item in json.loads(out)["questions"]]


def _planning(report: dict) -> int:
    """Count the planning questions seams score guessed after the held-out ones."""
    return report["planning_score"]["asked_question_count"] if report["planning_score"] else 0


def test_clean_answers_make_one_call_per_question(shop, monkeypatch, capsys) -> None:
    model = Scripted()
    code, out, _ = _score(monkeypatch, capsys, model, "--format", "json")
    report = json.loads(out)
    count = report["asked_question_count"]
    planning = _planning(report)
    assert code is ExitCode.CLEAN and count >= 10 and len(model.guesses) == count + planning
    assert report["question_count"] == count and report["unusable"] == [] and report["unusable_count"] == 0


def test_bad_json_twice_leaves_the_question_out(shop, monkeypatch, capsys) -> None:
    ids = _held_out(monkeypatch, capsys)
    count = len(ids)
    model = Scripted({1: [PROSE, '{"files": [1'], })
    code, out, _ = _score(monkeypatch, capsys, model, "--format", "json")
    report = json.loads(out)
    planning = _planning(report)
    assert code is ExitCode.CLEAN
    assert len(model.guesses) == count + planning + 1
    assert report["unusable"] == [{"id": ids[1], "error": NOT_JSON}] and report["unusable_count"] == 1
    assert report["question_count"] == count - 1 and report["asked_question_count"] == count
    assert ids[1] not in {item["id"] for item in report["questions"]}
    guess = next(item for item in report["models"] if item["step"] == "guess")
    assert guess["usage"]["calls"] == count + planning + 1

    code, out, _ = _score(monkeypatch, capsys, Scripted({1: [PROSE, PROSE]}))
    assert code is ExitCode.CLEAN
    assert f"The score rests on {count - 1} of {count} questions." in out
    assert f"Unusable answers: 1. Each question with one is left out of the score.\n  {ids[1]}. {NOT_JSON}" in out
    assert f"The guess model served {count + planning + 1} model calls" in out


def test_a_missing_path_then_a_good_answer_counts(shop, monkeypatch, capsys) -> None:
    ids = _held_out(monkeypatch, capsys)
    model = Scripted({0: [MISSING, GOOD]})
    code, out, _ = _score(monkeypatch, capsys, model, "--format", "json")
    report = json.loads(out)
    calls = len(ids) + _planning(report) + 1
    assert code is ExitCode.CLEAN
    assert len(model.guesses) == calls
    assert MISSING_ERROR in model.guesses[1][-1]["content"]
    assert report["unusable"] == [] and report["question_count"] == len(ids)
    assert next(item for item in report["models"] if item["step"] == "guess")["usage"]["calls"] == calls


def test_a_timeout_stops_the_run_with_exit_2_naming_question_kind_and_model(shop, monkeypatch, capsys) -> None:
    ids = _held_out(monkeypatch, capsys)
    model = Scripted({2: [TIMEOUT]})
    code, out, err = _score(monkeypatch, capsys, model, "--format", "json")
    assert code is ExitCode.TOOL_ERROR and out == ""
    assert len(model.guesses) == 3  # one call for the question that timed out, and no retry
    assert (f"Score error: The guess model command/fake-model gave no answer to question {ids[2]}, a timeout. "
            "Model request timed out after 120 seconds.") in err
    assert f"This run made {model.plans + 3} model calls" in err and len(err.strip().splitlines()) == 1


def test_more_than_a_fifth_unusable_stops_with_exit_2_and_lists_them(shop, monkeypatch, capsys) -> None:
    ids = _held_out(monkeypatch, capsys)
    allowed = len(ids) // 5
    fine = Scripted({index: ["", ""] for index in range(allowed)})
    code, out, _ = _score(monkeypatch, capsys, fine, "--format", "json")
    assert code is ExitCode.CLEAN and json.loads(out)["unusable_count"] == allowed

    over = Scripted({index: ["", ""] for index in range(allowed + 1)})
    code, out, err = _score(monkeypatch, capsys, over)
    assert code is ExitCode.TOOL_ERROR and out == ""
    assert f"no usable answer for {allowed + 1} of {len(ids)} questions, more than 20%" in err
    assert all(f"  Unusable {question}. {EMPTY}" in err for question in ids[:allowed + 1])
    assert f"This run made {over.plans + 2 * (allowed + 1)} model calls" in err.splitlines()[1]


def test_a_question_writing_timeout_stops_the_score_too(shop, monkeypatch, capsys) -> None:
    class Slow(Scripted):
        def complete(self, messages, **options):
            raise TIMEOUT

    code, _, err = _score(monkeypatch, capsys, Slow())
    assert code is ExitCode.TOOL_ERROR
    assert "The plan model command/fake-model gave no answer to the questions about shop/" in err
    assert ", a timeout." in err and "This run made 1 model call," in err


# Criterion 5. The timeout is 120 seconds by default, set by timeout_seconds in the model table.


@pytest.mark.parametrize("config", [
    {"provider": "command", "argv": ["model"]},
    {"provider": "ollama", "model": "gemma3:4b"},
    {"provider": "openai_compatible", "base_url": "http://127.0.0.1:9/v1", "model": "m"},
    {"provider": "anthropic", "model": "claude-haiku-5-5"},
    {"provider": "gemini", "model": "gemini-2.5-flash"},
])
def test_every_built_in_provider_waits_120_seconds_unless_timeout_seconds_says(config: dict) -> None:
    assert load(dict(config)).timeout == 120
    assert load({**config, "timeout_seconds": 7.5}).timeout == 7.5


def test_a_real_command_past_its_timeout_stops_score_with_exit_2(tmp_path: Path, monkeypatch, capsys) -> None:
    import shutil

    root = tmp_path / "shop"
    shutil.copytree(FIXTURES / "alone_py", root, ignore=shutil.ignore_patterns("seams.toml"))
    argv = json.dumps([sys.executable, "-c", "import time; time.sleep(30)"])
    (root / "seams.toml").write_text(f'[model]\nprovider = "command"\nargv = {argv}\ntimeout_seconds = 0.5\n')
    monkeypatch.chdir(root)
    assert run(["score"]) is ExitCode.TOOL_ERROR
    err = capsys.readouterr().err
    name = Path(sys.executable).name
    assert f"The plan model command/{name} gave no answer to the questions about " in err
    assert ", a timeout. Model command timed out after 0.5 seconds." in err


@pytest.mark.parametrize(("table", "error"), [
    ("timeout_seconds = 0", "[tool.seams.model] timeout_seconds must be a number of seconds above 0."),
    ('timeout_seconds = "soon"', "[tool.seams.model] timeout_seconds must be a number of seconds above 0."),
    ("timeout_seconds = 5\ntimeout = 5", "[tool.seams.model] sets both timeout and timeout_seconds."),
])
def test_a_bad_timeout_seconds_stops_before_any_call(shop, monkeypatch, capsys, table: str, error: str) -> None:
    (shop / "pyproject.toml").write_text(COMMAND_MODEL + table + "\n")
    model = Scripted()
    code, _, err = _score(monkeypatch, capsys, model)
    assert code is ExitCode.TOOL_ERROR and error in err and model.guesses == []


def test_a_group_table_timeout_seconds_wins_over_the_base_timeout(shop) -> None:
    from codeseams.model_rules.settings import load_settings

    (shop / "pyproject.toml").write_text(COMMAND_MODEL + "timeout = 60\n\n[tool.seams.model.guess]\ntimeout_seconds = 9\n")
    settings = load_settings(shop)
    assert settings.model_for("guess")["timeout_seconds"] == 9 and "timeout" not in settings.model_for("guess")
    assert settings.model_for("plan")["timeout"] == 60


# seams models test checks answers the same way, on the Python and on the TypeScript sample.


@pytest.mark.parametrize("sample", ["python", "typescript"])
def test_models_test_retries_and_stops_on_a_timeout(shop, monkeypatch, capsys, sample: str) -> None:
    model = Scripted({0: [MISSING, GOOD], 1: [PROSE, PROSE], 3: [TIMEOUT]})
    monkeypatch.setattr(codeseams.model_commands.models_cli, "load_model", lambda config: model)
    code = run(["models", "test", "--sample", sample])
    err = capsys.readouterr().err
    assert code is ExitCode.TOOL_ERROR and len(model.guesses) == 6
    assert "The model command/fake-model timed out on question" in err and ", a timeout." in err


def test_a_prediction_leaves_a_question_out_of_both_layouts_when_either_answer_was_unusable() -> None:
    from codeseams.planning.predict import _report, render

    def guess(number: int, lines: int) -> dict:
        return {"id": f"q{number}", "question": f"Where is part {number}?", "answer_file": "a.py", "lines_read": lines,
                "first_file_right": True, "missed": False, "unusable": False}

    current = [guess(number, 100) for number in range(1, 11)]
    planned = [guess(number, 40) for number in range(1, 11)]
    planned[3] = {**planned[3], "unusable": True, "error": NOT_JSON}
    prediction = _report(current, planned, 20, "fake")
    assert prediction["held_out_count"] == 10 and prediction["scored_question_count"] == 9
    assert prediction["unusable"] == [{"id": "q4", "layout": "planned", "error": NOT_JSON}]
    assert "q4" not in {item["id"] for item in prediction["questions"]}
    text = "\n".join(render(prediction))
    assert "The prediction rests on 9 of 10 held-out questions. 1 unusable answer left 1 out." in text
    assert f"  Unusable q4 on the planned layout. {NOT_JSON}" in text


# seams plan. Naming and renaming answers are checked and retried too, and a model that gives no answer stops it.

NAMING_TIMEOUT = ("Plan error: The plan model command/fake-model gave no answer to the request to name the modules, "
                  "a timeout. Model request timed out after 120 seconds.")


class Planner(Scripted):
    """A scripted fake model that also answers the plan's naming and renaming prompts from their own lists.

    A naming call past its list gets one clear label per module, and a renaming call past its list renames each
    vague module to clear_<n>.
    """

    def __init__(self, naming: list[object] | None = None, renaming: list[object] | None = None,
                 script: dict[int, list[object]] | None = None, first: str = "part") -> None:
        super().__init__(script)
        self.naming, self.renaming, self.first = naming or [], renaming or [], first
        self.naming_calls: list[list[dict[str, str]]] = []
        self.renaming_calls: list[list[dict[str, str]]] = []

    def complete(self, messages: list[dict[str, str]], **options: object) -> str:
        prompt = messages[0]["content"]
        if prompt.startswith("Name and describe"):
            return self._answer(self.naming, self.naming_calls, messages, self._labels(prompt))
        if prompt.startswith("These module names are vague"):
            return self._answer(self.renaming, self.renaming_calls, messages, '{"names": {"helpers": "clear_1"}}')
        return super().complete(messages, **options)

    @staticmethod
    def _answer(answers: list[object], calls: list, messages: list, default: str) -> str:
        calls.append(messages)
        answer = answers[len(calls) - 1] if len(calls) <= len(answers) else default
        if isinstance(answer, Exception):
            raise answer
        return answer

    def _labels(self, prompt: str) -> str:
        count = prompt.count("'members'")
        names = [self.first] + [f"part_{number}" for number in range(2, count + 1)]
        return json.dumps({"modules": [{"name": name, "purpose": f"Holds part {number}."}
                                       for number, name in enumerate(names, 1)]})


def _plan(monkeypatch: pytest.MonkeyPatch, capsys, model: Planner, *extra: str) -> tuple[int, str, str]:
    monkeypatch.setattr(codeseams.cli, "load_model", lambda config: model)
    code = run(["plan", "--seed", "1", *extra])
    out, err = capsys.readouterr()
    return code, out, err


def _plan_calls(report: dict) -> int:
    return next(item for item in report["models"] if item["step"] == "plan")["usage"]["calls"]


def test_plan_naming_bad_json_then_a_good_answer_names_the_modules(shop, monkeypatch, capsys) -> None:
    model = Planner(naming=[PROSE])
    code, out, _ = _plan(monkeypatch, capsys, model, "--json")
    report = json.loads(out)
    assert code is ExitCode.CLEAN and len(model.naming_calls) == 2
    first, retry = model.naming_calls
    assert retry[0] == first[0] and retry[1]["content"] == retry_message(NOT_JSON)
    assert report["status"] == "The model named and described the modules."
    assert report["modules"][0]["name"] == "part"
    assert _plan_calls(report) == 2 + model.plans  # both naming calls are counted with the question writing


@pytest.mark.parametrize(("answers", "error"), [
    (["", "{}"], 'The answer has no "modules" key.'),
    ([PROSE, '{"modules": []}'], 'The "modules" value must hold at least 1 item.'),
    ([json.dumps({"modules": [{}] * 40})] * 2, 'The "modules" list must hold'),
])
def test_plan_naming_unusable_twice_leaves_the_modules_unnamed(shop, monkeypatch, capsys, answers, error) -> None:
    model = Planner(naming=answers)
    code, out, _ = _plan(monkeypatch, capsys, model, "--json")
    report = json.loads(out)
    assert code is ExitCode.CLEAN and len(model.naming_calls) == 2
    assert report["status"].startswith(f"The plan model gave no usable names after 2 calls. {error}")
    assert report["status"].endswith("Modules are unnamed and have empty purposes.")
    assert all(module["name"].startswith("unnamed_") for module in report["modules"])


def test_a_plan_naming_timeout_stops_with_exit_2_and_writes_no_plan(shop, monkeypatch, capsys) -> None:
    model = Planner(naming=[TIMEOUT])
    code, out, err = _plan(monkeypatch, capsys, model)
    assert code is ExitCode.TOOL_ERROR and out == ""
    assert len(model.naming_calls) == 1 and model.guesses == []
    assert NAMING_TIMEOUT in err and "This run made 1 model call," in err and "No plan was written." in err
    assert not (shop / "seams.plan.toml").exists()


def test_a_plan_naming_provider_error_stops_with_exit_2(shop, monkeypatch, capsys) -> None:
    code, _, err = _plan(monkeypatch, capsys, Planner(naming=[ModelError("the server said 500")]))
    assert code is ExitCode.TOOL_ERROR and not (shop / "seams.plan.toml").exists()
    assert "gave no answer to the request to name the modules, a provider error. The server said 500." in err


def test_plan_renaming_is_checked_and_retried_then_a_timeout_stops(shop, monkeypatch, capsys) -> None:
    model = Planner(renaming=['{"names": {}}'], first="helpers")
    code, out, _ = _plan(monkeypatch, capsys, model, "--json")
    assert code is ExitCode.CLEAN and len(model.renaming_calls) == 2
    error = 'The "names" value has no new name for the module "helpers".'
    assert model.renaming_calls[1][1]["content"] == retry_message(error)
    assert json.loads(out)["modules"][0]["suggested_name"] == "clear_1"

    model = Planner(renaming=[TIMEOUT], first="helpers")
    code, out, err = _plan(monkeypatch, capsys, model, "--force")
    assert code is ExitCode.TOOL_ERROR and out == "" and len(model.renaming_calls) == 1
    assert "gave no answer to the request to rename the vague modules, a timeout." in err


def test_a_plan_prediction_timeout_stops_with_exit_2_naming_the_question(shop, monkeypatch, capsys) -> None:
    model = Planner(script={1: [TIMEOUT]})
    code, out, err = _plan(monkeypatch, capsys, model)
    assert code is ExitCode.TOOL_ERROR and out == "" and len(model.guesses) == 2
    assert ("Plan error: seams.plan.toml was written, but its score was not predicted. The guess model "
            "command/fake-model gave no answer to question q") in err
    assert ", a timeout. Model request timed out after 120 seconds." in err


def test_a_plan_prediction_over_a_fifth_unusable_stops_with_exit_2(shop, monkeypatch, capsys) -> None:
    model = Planner(script={index: ["", ""] for index in range(100)})
    code, out, err = _plan(monkeypatch, capsys, model)
    assert code is ExitCode.TOOL_ERROR and out == ""
    assert "Plan error: seams.plan.toml was written, but its score was not predicted." in err
    assert "more than 20%" in err and "  Unusable q" in err and EMPTY in err


@pytest.fixture
def ts_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The TypeScript plan fixture with a command model set. It needs Node."""
    import shutil

    from codeseams.js_files.js_helper import HelperError, find_node

    try:
        find_node()
    except HelperError:
        pytest.skip("Node is not installed here.")
    root = tmp_path / "project"
    shutil.copytree(FIXTURES.parent / "fixtures" / "js_plan", root)
    (root / "seams.toml").write_text("max_module_lines = 12\n" + COMMAND_MODEL.replace("[tool.seams.model]", "[model]"))
    monkeypatch.chdir(root)
    return root


def test_ts_plan_naming_is_retried_and_a_timeout_stops_it(ts_project, monkeypatch, capsys) -> None:
    model = Planner(naming=['{"modules": "x"}'])
    code, out, _ = _plan(monkeypatch, capsys, model, "--json")
    assert code is ExitCode.CLEAN and len(model.naming_calls) == 2
    assert model.naming_calls[1][1]["content"] == retry_message('The "modules" value must be a list.')
    assert json.loads(out)["modules"][0]["name"] == "part"

    model = Planner(naming=[TIMEOUT])
    code, out, err = _plan(monkeypatch, capsys, model, "--force")
    assert code is ExitCode.TOOL_ERROR and out == "" and NAMING_TIMEOUT in err
