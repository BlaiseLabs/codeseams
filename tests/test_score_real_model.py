"""Test the score the way a real model behaves, with prompts that fit and answers that are sometimes prose."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

import pytest

from codeseams.cli import build_parser, run
from codeseams.exits import ExitCode
from codeseams.models import Command
from codeseams.scoring.score import (
    GUESS_MAX_TOKENS,
    PLAN_SOURCE_LIMIT,
    ScoreError,
    _pick_files,
    score_project,
    source_files,
)

FAKE_MODEL = Path(__file__).parent / "fixtures" / "fake_command_model.py"
PROMPT_LIMIT = 20_000


def _function(name: str, body_lines: int) -> str:
    """Write one documented function with a body of the given length."""
    body = "".join(f"    total = total + {line}  # keep adding the next small amount\n" for line in range(body_lines))
    return f'def {name}(total):\n    """Add up the amounts for {name.replace("_", " ")}."""\n{body}    return total\n\n'


def _forty_files(root: Path) -> None:
    """Write 38 Python files and 2 JavaScript files. Some are far longer than one prompt may carry."""
    for number in range(38):
        path = root / f"area{number % 4}" / f"part{number}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        functions = 120 if number % 10 == 0 else 3
        text = f'"""Handle the work of area part {number}."""\n\n'
        text += "".join(_function(f"step_{number}_{index}", 6) for index in range(functions))
        if number == 7:
            text += "".join(f"A_VERY_LONG_SETTING_NAME_THAT_TAKES_ROOM_{index} = {index}\n" for index in range(500))
        path.write_text(text)
    for number in range(2):
        lines = [f"// Draw the screen for view {number}."]
        for index in range(200 if number == 0 else 4):
            lines += [f"// Show item {index}.", f"export function show{number}x{index}(page) {{",
                      *[f"  page.add({value}); // one more row for the list" for value in range(8)], "}"]
        (root / "web").mkdir(exist_ok=True)
        (root / "web" / f"view{number}.js").write_text("\n".join(lines) + "\n")


class Recorder:
    """Answer like the fake command model in process, and keep every prompt with its token budget."""

    name = "recorder"

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []
        sys.path.insert(0, str(FAKE_MODEL.parent))
        import fake_command_model

        sys.path.remove(str(FAKE_MODEL.parent))
        self.fake = fake_command_model

    def complete(self, messages: list[dict[str, str]], *, max_tokens: int = 1024, **_: object) -> str:
        """Record the request, then answer it."""
        prompt = "\n\n".join(message["content"] for message in messages)
        self.calls.append((prompt, max_tokens))
        if prompt.startswith("Write "):
            return self.fake.plan_answer(prompt, 1000)
        return self.fake.guess_answer(prompt)


def test_no_prompt_is_longer_than_20000_characters_on_forty_files(tmp_path: Path) -> None:
    """Questions are written with one call per drawn file, each carrying only that file's source."""
    _forty_files(tmp_path)
    files = list(source_files(tmp_path))
    assert len(files) == 40
    assert max(len(file.text) for file in files) > 3 * PLAN_SOURCE_LIMIT
    model = Recorder()

    score_project(tmp_path, model, model, seed=3)

    longest = max(len(prompt) for prompt, _ in model.calls)
    assert longest <= PROMPT_LIMIT, longest
    draws = Counter(file.path for file in _pick_files(files, 3, 100))
    plans = [(prompt, tokens) for prompt, tokens in model.calls if prompt.startswith("Write ")]
    assert len(plans) == len(draws)
    for (prompt, tokens), count in zip(plans, draws.values()):
        assert prompt.startswith(f"Write {count} plain question")
        assert tokens >= 80 * count
    guesses = [prompt for prompt, tokens in model.calls if not prompt.startswith("Write ")]
    assert guesses and all("at most 10 files" in prompt for prompt in guesses)
    assert all(tokens == GUESS_MAX_TOKENS for prompt, tokens in model.calls if prompt in guesses)


def test_a_long_file_is_cut_to_its_definitions_and_docstrings(tmp_path: Path) -> None:
    """A long file's prompt keeps each function's signature and docstring and leaves out its body."""
    _forty_files(tmp_path)
    model = Recorder()

    score_project(tmp_path, model, model, seed=3)

    prompt = next(prompt for prompt, _ in model.calls if "def step_0_0(total)" in prompt)
    assert '"""Add up the amounts for step 0 119."""' in prompt
    assert "keep adding the next small amount" not in prompt
    script = next(prompt for prompt, _ in model.calls if "show0x0" in prompt.partition("\nSOURCE\n")[2])
    assert "// Show item 199." in script and "export function show0x199(page) {" in script
    assert "one more row for the list" not in script


def _command(every: int) -> Command:
    """Run the fake command model, giving prose for about one guess in every."""
    return Command([sys.executable, str(FAKE_MODEL), str(every)])


def test_a_prose_guess_is_left_out_of_the_score_and_the_report_lists_it(tmp_path: Path) -> None:
    """A guess with no JSON after the retry is left out, not the end of the run, and the score rests on N of M."""
    _forty_files(tmp_path)

    report = score_project(tmp_path, _command(6), _command(6), seed=3)

    marked = report["unusable"]
    assert 0 < len(marked) <= report["asked_question_count"] / 5
    assert report["question_count"] == report["asked_question_count"] - len(marked)
    assert all(item["error"] == "The answer is not a JSON object." for item in marked)
    assert not any("kindly" in item["question"] for item in report["questions"])
    assert {item["id"] for item in marked}.isdisjoint(item["id"] for item in report["questions"])


def test_the_run_stops_when_more_than_a_fifth_of_guesses_are_unusable(tmp_path: Path) -> None:
    """Every guess in prose leaves nothing to score, so the run stops with a plain reason."""
    _forty_files(tmp_path)

    with pytest.raises(ScoreError, match="more than 20%"):
        score_project(tmp_path, _command(1), _command(1000), seed=3)


def test_seams_score_with_a_command_model_reports_unusable_answers(tmp_path: Path, monkeypatch, capsys) -> None:
    """The command prints the unusable answers in the terminal and in JSON, and exits 0."""
    _forty_files(tmp_path)
    argv = json.dumps([sys.executable, str(FAKE_MODEL), "6"])
    (tmp_path / "pyproject.toml").write_text(f'[tool.seams.model]\nprovider = "command"\nargv = {argv}\n')
    monkeypatch.chdir(tmp_path)

    assert run(["score", "--seed", "3", "--format", "json"]) is ExitCode.CLEAN
    report = json.loads(capsys.readouterr().out)
    count = len(report["unusable"])
    assert count > 0 and report["unusable_count"] == count

    assert run(["score", "--seed", "3"]) is ExitCode.CLEAN
    out = capsys.readouterr().out
    assert f"The score rests on {30 - count} of 30 questions." in out
    assert f"Unusable answers: {count}." in out
    assert f"  {report['unusable'][0]['id']}. The answer is not a JSON object." in out


def test_every_command_says_what_it_does_in_help(capsys) -> None:
    """seams --help no longer says that every command is not built yet."""
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--help"])
    text = capsys.readouterr().out
    assert "score" in text and "Measure how many lines a newcomer reads" in text
    assert "Suggest small modules" in text
    assert "score is not built yet" not in text and "plan is not built yet" not in text
