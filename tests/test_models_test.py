"""Test seams models test: the bundled sample, the ranking rule, the result, the unreliable mark and plan's warning."""

from __future__ import annotations

import json
import os
import socket
import statistics
import sys
import time
from pathlib import Path

import pytest
from test_predict import LAPTOPS, tokens

import codeseams.model_commands.models_cli
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.model_commands.local_model import find_local_model
from codeseams.model_rules.model_marks import MARKS_FILE, config_key
from codeseams.model_commands.model_sample import UNITS, load_sample
from codeseams.model_commands.model_test import BIGGER_MODEL, NEEDS_PURPOSES, ranks_right, run_test, summary
from codeseams.scoring.score import guess_prompt
from codeseams.model_rules.usage import Counted, Usage

FIXTURES = Path(__file__).parent / "fixtures"
GUESSER = FIXTURES / "sample_guesser.py"


def _project(root: Path, mode: str, extra: str = "") -> Path:
    """Write a small Python project whose guess model is the sample guesser, starting in *mode*."""
    (root / "mode.txt").write_text(mode)
    argv = json.dumps([sys.executable, str(GUESSER), str(root / "mode.txt")])
    (root / "pkg").mkdir()
    (root / "pkg" / "__init__.py").write_text('"""Hold the package."""\n')
    for name in ("store", "web", "tally"):
        body = "".join(f"\n\ndef {name}_{index}(value):\n    return value + {index}\n" for index in range(4))
        (root / "pkg" / f"{name}.py").write_text(f'"""Handle the {name} jobs."""\n{body}')
    (root / "pyproject.toml").write_text(f'[tool.seams]\n{extra}\n[tool.seams.model]\nprovider = "command"\n'
                                         f"argv = {argv}\n")
    return root


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    return _project(tmp_path, "right")


def _test_json(capsys) -> tuple[ExitCode, dict, str]:
    code = run(["models", "test", "--format", "json"])
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err


# The bundled sample.


def test_the_sample_has_30_questions_each_answered_in_both_layouts() -> None:
    for language in ("python", "typescript"):
        sample = load_sample(language)
        better, worse = {f.path: f for f in sample.better}, {f.path: f for f in sample.worse}
        assert len(sample.questions) == 30
        assert all(q["better_file"] in better and q["worse_file"] in worse for q in sample.questions)
        assert sum(f.lines for f in sample.better) == sum(f.lines for f in sample.worse)
        assert len(sample.worse) < len(sample.better)
    assert all(f.path.endswith(".ts") for f in load_sample("typescript").better)
    assert "src/index.ts" in {f.path for f in load_sample("typescript").better}


def test_without_purpose_lines_the_guesser_sees_paths_alone() -> None:
    sample = load_sample("python", purpose_lines=False)
    prompt = guess_prompt({"question": "Where?"}, sample.better)
    assert " # " not in prompt and UNITS[1].purpose not in prompt and "library/members/signup.py" in prompt
    assert UNITS[1].purpose in guess_prompt({"question": "Where?"}, load_sample("python").better)


# Criterion 1. Right first time is the share of questions whose first named file holds the answer.


def test_right_first_time_is_the_share_whose_first_named_file_holds_the_answer(project: Path, capsys) -> None:
    (project / "mode.txt").write_text("first")
    code, result, _ = _test_json(capsys)
    sample = load_sample("python")
    first = {"better": sample.better[0].path, "worse": sample.worse[0].path}
    expected = {layout: 100 * sum(q[f"{layout}_file"] == first[layout] for q in sample.questions) / 30
                for layout in first}
    assert code is ExitCode.CLEAN
    for layout in first:
        assert result["layouts"][layout]["right_first_time_pct"] == round(expected[layout], 1)
    assert result["right_first_time_pct"] == round((expected["better"] + expected["worse"]) / 2, 1)


# Criterion 2. Right way means the better layout's median is at least 10% lower. Ties are the wrong way.


@pytest.mark.parametrize(("better", "worse", "right"), [
    (90, 100, True), (91, 100, False), (100, 100, False), (120, 100, False), (0, 0, False), (84, 432, True),
    (89.5, 99.5, True),
])
def test_the_ranking_is_right_only_at_10_percent_lower_or_more(better: float, worse: float, right: bool) -> None:
    assert ranks_right(better, worse) is right


# Criterion 3. Terminal and JSON results with calls and cost. Either ranking exits 0.


def test_json_result_has_every_measure_with_calls_cost_and_model(project: Path, capsys) -> None:
    code, result, _ = _test_json(capsys)
    assert code is ExitCode.CLEAN
    assert result["ranking_correct"] is True and result["ranking"] == "right"
    assert result["question_count"] == 30 and result["guess_count"] == 60
    assert result["right_first_time_pct"] == 100.0
    assert result["seconds_per_question"] > 0
    better, worse = (result["layouts"][name]["median_lines_read"] for name in ("better", "worse"))
    assert better < worse and result["lower_on_better_pct"] == round((worse - better) * 100 / worse, 1)
    usage = result["usage"]
    assert usage["calls"] == 60 and usage["cost_usd"] is None
    # A command model reports no tokens, so both counts are the local estimate and are marked so.
    assert usage["input_tokens"] > 0 and usage["output_tokens"] > 0 and usage["tokens_estimated"] is True
    assert result["models"] == [{"provider": "command", "name": Path(sys.executable).name, "step": "guess"}]
    assert result["marked_unreliable"] is False and result["suggestions"] == []
    assert len(result["questions"]) == 30 and result["unusable"] == []


def test_terminal_result_names_each_measure_in_plain_words(project: Path, capsys) -> None:
    assert run(["models", "test"]) is ExitCode.CLEAN
    out = capsys.readouterr().out
    for words in ("Median lines read", "Right first time: 100% of 60 guesses.", "Seconds per question: ",
                  "Ranking: right. Median lines read is ", "Model calls: 60. Tokens: ", " out (estimated). Cost: unpriced.",
                  f"Model command/{Path(sys.executable).name}"):
        assert words in out


def test_a_typescript_project_gets_the_typescript_sample(project: Path, capsys) -> None:
    (project / "pyproject.toml").rename(project / "seams.toml")
    text = (project / "seams.toml").read_text().replace("[tool.seams.model]", "[model]").replace("[tool.seams]", "")
    (project / "seams.toml").write_text(text)
    (project / "package.json").write_text("{}\n")
    code, result, _ = _test_json(capsys)
    assert code is ExitCode.CLEAN and result["sample"] == "typescript" and result["ranking_correct"]
    assert all(item["better_file"].endswith(".ts") for item in result["questions"])


# Criterion 3. With no model reachable it exits 2 with a plain message and makes no cloud call.


def test_no_model_and_no_local_server_exits_2_and_asks_only_the_loopback_address(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    monkeypatch.chdir(tmp_path)
    closed = _closed_port()
    monkeypatch.setattr(codeseams.model_commands.models_cli, "find_local_model", lambda: find_local_model(
        f"http://127.0.0.1:{closed}", f"http://127.0.0.1:{closed}", 0.5))
    hosts: list[object] = []
    real = socket.socket.connect

    def connect(self, address):
        hosts.append(address[0])
        return real(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    assert run(["models", "test"]) is ExitCode.TOOL_ERROR
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == codeseams.model_commands.models_cli.NO_MODEL
    assert hosts and set(hosts) == {"127.0.0.1"}
    assert not (tmp_path / MARKS_FILE).exists()


def test_a_configured_model_that_does_not_answer_exits_2_and_stores_nothing(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "seams.toml").write_text(f'[model]\nprovider = "ollama"\nmodel = "gemma3:4b"\n'
                                         f'base_url = "http://127.0.0.1:{_closed_port()}"\n')
    assert run(["models", "test", "--format", "json"]) is ExitCode.TOOL_ERROR
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Could not reach the model ollama/gemma3:4b" in captured.err and "Traceback" not in captured.err
    assert not (tmp_path / MARKS_FILE).exists()


def test_a_model_that_stops_answering_partway_exits_2_and_keeps_the_mark_as_it_was(project: Path, capsys) -> None:
    (project / "mode.txt").write_text("invert")
    assert run(["models", "test"]) is ExitCode.CLEAN
    marks = (project / MARKS_FILE).read_text()
    (project / "mode.txt").write_text("die-40")
    capsys.readouterr()
    assert run(["models", "test"]) is ExitCode.TOOL_ERROR
    err = capsys.readouterr().err
    assert "failed on question q11" in err and "nothing was stored" in err
    assert (project / MARKS_FILE).read_text() == marks


def test_too_many_unusable_answers_give_no_result_and_no_mark(project: Path, capsys) -> None:
    (project / "mode.txt").write_text("prose")
    assert run(["models", "test"]) is ExitCode.TOOL_ERROR
    assert "no usable answer for 13 of 60 guesses, more than 20%" in capsys.readouterr().err
    assert not (project / MARKS_FILE).exists()


# Criterion 4. A wrong ranking marks the config unreliable, and seams plan warns until a test passes.


def test_a_wrong_ranking_exits_0_and_stores_a_mark_for_that_config(project: Path, capsys) -> None:
    (project / "mode.txt").write_text("invert")
    code, result, _ = _test_json(capsys)
    assert code is ExitCode.CLEAN
    assert result["ranking_correct"] is False and result["ranking"] == "wrong" and result["marked_unreliable"]
    assert result["layouts"]["better"]["median_lines_read"] > result["layouts"]["worse"]["median_lines_read"]
    saved = json.loads((project / MARKS_FILE).read_text())
    from codeseams.model_rules.settings import load_settings

    settings = load_settings(project)
    key = config_key(settings.model_for("guess"), True)
    assert list(saved["unreliable"]) == [key]
    assert saved["unreliable"][key]["model"] == f"command/{Path(sys.executable).name}"


def test_plan_warns_and_marks_predictions_unreliable_until_a_test_passes(project: Path, capsys) -> None:
    assert _plan(capsys)[0]["prediction_reliable"] is True  # Never tested.
    (project / "mode.txt").write_text("invert")
    run(["models", "test"])
    capsys.readouterr()

    report, err = _plan(capsys)
    assert report["prediction_reliable"] is False and report["prediction"] is not None
    assert "ranks layouts the wrong way, so the predicted score is unreliable" in err
    assert run(["plan", "--score", "--json"]) is ExitCode.CLEAN
    captured = capsys.readouterr()
    assert json.loads(captured.out)["prediction_reliable"] is False and "unreliable" in captured.err

    (project / "mode.txt").write_text("right")
    assert run(["models", "test"]) is ExitCode.CLEAN
    assert "The unreliable mark for this model config is cleared" in capsys.readouterr().out
    report, err = _plan(capsys)
    assert report["prediction_reliable"] is True and "unreliable" not in err


def test_the_mark_belongs_to_one_config_so_another_model_or_purpose_setting_is_not_warned(
    project: Path, capsys,
) -> None:
    (project / "mode.txt").write_text("invert")
    run(["models", "test"])
    capsys.readouterr()
    settings = (project / "pyproject.toml").read_text()
    (project / "pyproject.toml").write_text(settings.replace("[tool.seams]\n", "[tool.seams]\npurpose_lines = false\n"))
    assert _plan(capsys)[0]["prediction_reliable"] is True
    (project / "pyproject.toml").write_text(settings + 'timeout = 60\n')
    assert _plan(capsys)[0]["prediction_reliable"] is False  # A timeout is not part of a model's identity.
    # A plan model that answers, but with its own argv. One that fails would stop seams plan with exit 2.
    other = json.dumps([sys.executable, str(GUESSER), str(project / "mode.txt"), "other"])
    (project / "pyproject.toml").write_text(settings + f'\n[tool.seams.model.plan]\nargv = {other}\n')
    assert _plan(capsys)[0]["prediction_reliable"] is False  # The plan model does not guess.


def _plan(capsys) -> tuple[dict, str]:
    assert run(["plan", "--force", "--json"]) is ExitCode.CLEAN
    captured = capsys.readouterr()
    return json.loads(captured.out), captured.err


# Criterion 5. purpose_lines is on by default. A wrong ranking suggests a larger model, and descriptions when off.


def test_purpose_lines_is_on_by_default_and_must_be_true_or_false(project: Path, capsys) -> None:
    from codeseams.model_rules.settings import load_settings

    assert load_settings(project).get("purpose_lines") is True
    (project / "pyproject.toml").write_text('[tool.seams]\npurpose_lines = "yes"\n')
    assert run(["models", "test"]) is ExitCode.TOOL_ERROR
    assert "purpose_lines must be true or false" in capsys.readouterr().err


def test_a_wrong_ranking_with_descriptions_on_suggests_only_a_larger_model(project: Path, capsys) -> None:
    (project / "mode.txt").write_text("invert")
    assert run(["models", "test"]) is ExitCode.CLEAN
    out = capsys.readouterr().out
    assert "Ranking: wrong." in out and BIGGER_MODEL in out and NEEDS_PURPOSES not in out


def test_a_wrong_ranking_with_descriptions_off_also_says_the_model_needs_them(tmp_path: Path, monkeypatch,
                                                                             capsys) -> None:
    monkeypatch.chdir(tmp_path)
    _project(tmp_path, "invert", "purpose_lines = false")
    code, result, _ = _test_json(capsys)
    assert code is ExitCode.CLEAN and result["purpose_lines"] is False
    assert result["suggestions"] == [BIGGER_MODEL, NEEDS_PURPOSES]
    assert run(["models", "test"]) is ExitCode.CLEAN
    assert "Set purpose_lines = true in [tool.seams]." in capsys.readouterr().out


def test_score_and_plan_guess_on_paths_alone_when_purpose_lines_is_off(tmp_path: Path) -> None:
    from test_predict import Stub

    from codeseams.scoring.score import score_project

    _project(tmp_path, "right")
    for purposes in (True, False):
        stub = Stub()
        score_project(tmp_path, stub, stub, purpose_lines=purposes)
        guesses = [prompt for prompt in stub.prompts if "\nFILES\n" in prompt]
        assert guesses and all(("Handle the store jobs." in prompt) is purposes for prompt in guesses)


# Criterion 6. The 30-question sample fits 3 minutes with a 4B model on the reference laptops.


class LaptopGuesser:
    """Name the answer file first and then others by number, and add up the seconds a laptop's local model would take."""

    name = "laptop"

    def __init__(self, prompt_speed: float, answer_speed: float, named: int = 3) -> None:
        self.speeds, self.named = (prompt_speed, answer_speed), named
        self.seconds, self.previous = 0.0, ""
        homes = [(q, layout) for q in load_sample("python").questions for layout in ("better", "worse")]
        self.answers = {(q["question"], q[f"{layout}_file"]) for q, layout in homes}

    def complete(self, messages, **_: object) -> str:
        prompt = messages[-1]["content"]
        lines = prompt.partition("\nFILES\n")[2].partition("\nQUESTION\n")[0].splitlines()
        tree = [line.partition(" ")[2].partition(" # ")[0] for line in lines]
        question = prompt.rpartition("\nQUESTION\n")[2]
        answer = next(number for number, path in enumerate(tree, 1) if (question, path) in self.answers)
        others = [number for number in range(len(tree), 0, -1) if number != answer]
        text = json.dumps({"files": [answer] + others[:self.named - 1]})
        unread = prompt[len(os.path.commonprefix([prompt, self.previous])):]
        self.previous = prompt
        self.seconds += tokens(unread) / self.speeds[0] + tokens(text) / self.speeds[1]
        return text


# Guesses name files by number, so a small model writes a few tokens per answer. A 4B model naming 3 or 5 files fits on
# both 16 GB laptops, the slowest being the x86 one with no GPU at about 130 and 165 seconds. One that names all 10
# files every time needs about 240 seconds there, see docs/DEFAULTS.md.
@pytest.mark.parametrize("named", [3, 5])
@pytest.mark.parametrize("laptop", [name for name in LAPTOPS if name.endswith("-4b")])
def test_the_sample_fits_3_minutes_with_a_4b_model_at_laptop_speed(laptop: str, named: int) -> None:
    """The tool's own time is measured, and the model's time is added up at the reference laptop speeds."""
    model = LaptopGuesser(*LAPTOPS[laptop], named=named)
    sample = load_sample("python")
    start = time.perf_counter()
    result = summary(run_test(Counted(model, Usage()), sample), sample, True)
    elapsed = time.perf_counter() - start
    assert result["ranking_correct"] and result["guess_count"] == 60
    assert elapsed < 5, f"the tool alone took {elapsed:.1f} seconds"
    assert elapsed + model.seconds < 180, f"{laptop}: {elapsed:.0f} s in the tool and {model.seconds:.0f} s in the model"


def test_seconds_per_question_is_the_mean_time_of_one_guess(monkeypatch) -> None:
    ticks = iter(float(n) for n in range(1000))
    monkeypatch.setattr("codeseams.model_commands.model_test.time.perf_counter", lambda: next(ticks))
    sample = load_sample("python")
    guesses = run_test(Counted(LaptopGuesser(1e9, 1e9), Usage()), sample)
    assert statistics.fmean(item["seconds"] for items in guesses.values() for item in items) == 1.0
    assert summary(guesses, sample, True)["seconds_per_question"] == 1.0


def _closed_port() -> int:
    """Return a loopback port nothing listens on."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]
