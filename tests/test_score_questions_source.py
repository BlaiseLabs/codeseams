"""Questions point at the source file that holds the behaviour, not at a test that mentions it too."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from model_servers import FIXTURES
from test_held_out import COMMAND_MODEL, QUESTIONS, Prompts

import codeseams.cli
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.scoring.score import score_project, source_files

BOARD = '''"""Approve or turn down requests posted on the board."""


def approve_request(person, request):
    """Approve a request, but only for someone connected to their account."""
    if not person.connected:
        raise PermissionError("connect your account before you approve a request")
    request.approved = True
    return request
'''

# The test is far longer than the source, so a size-weighted draw would pick it nearly every time.
BOARD_TEST = '''"""Check that approving a request needs a connected account."""

import pytest

from board import approve_request


def test_approve_request_needs_a_connected_account():
    """Someone who is not connected to their account cannot approve a request."""
    with pytest.raises(PermissionError):
        approve_request(Person(connected=False), Request())
''' + "".join(f"\n\ndef test_approve_case_{index}():\n    assert approve_request\n" for index in range(200))


class Planner:
    """Write one question per draw on the file's first definition, and guess the first listed file."""

    name = "stub"

    def __init__(self) -> None:
        self.guess_prompts: list[str] = []
        self.count = 0

    def complete(self, messages: list[dict[str, str]], **_: object) -> str:
        prompt = messages[-1]["content"]
        if prompt.startswith("Write "):
            definition = json.loads(prompt.partition("\nDEFINITIONS\n")[2].partition("\nSOURCE\n")[0])[0]
            questions = []
            for _ in range(int(prompt.split()[1])):
                self.count += 1
                questions.append({"question": f"What happens in case {self.count} when someone is not connected?",
                                  "definition": definition})
            return json.dumps({"questions": questions})
        self.guess_prompts.append(prompt)
        return json.dumps({"files": [1]})


@pytest.fixture
def board(tmp_path: Path) -> Path:
    """A project where a source file and a much longer test file both mention approving a request."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "board.py").write_text(BOARD)
    (tmp_path / "src" / "notices.py").write_text('"""Post notices."""\n\n\ndef post_notice():\n    return 1\n')
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_board.py").write_text(BOARD_TEST)
    return tmp_path


def test_questions_anchor_in_the_source_file_and_tests_stay_out_of_the_tree_and_totals(board: Path) -> None:
    model = Planner()
    report = score_project(board, model, model, seed=3)

    anchors = {question["answer_file"] for question in report["questions"]}
    assert "src/board.py" in anchors and not any(path.startswith("tests/") for path in anchors)
    assert model.guess_prompts and not any("tests/test_board.py" in prompt for prompt in model.guess_prompts)
    source_total = sum(file.lines for file in source_files(board))
    assert all(question["lines_read"] <= source_total for question in report["questions"])
    assert {file.path for file in source_files(board)} == {"src/board.py", "src/notices.py"}


def test_include_tests_keeps_tests_as_anchors_and_in_the_tree(board: Path) -> None:
    model = Planner()
    report = score_project(board, model, model, seed=3, include_tests=True)

    anchors = {question["answer_file"] for question in report["questions"]}
    assert "tests/test_board.py" in anchors
    assert all("tests/test_board.py" in prompt for prompt in model.guess_prompts)
    assert "tests/test_board.py" in {file.path for file in source_files(board, include_tests=True)}


@pytest.fixture
def shop(tmp_path: Path, monkeypatch) -> Path:
    """The Python shop fixture, which has a tests folder, with the command model set, as the working folder."""
    root = tmp_path / "repo"
    shutil.copytree(FIXTURES / "alone_py", root, ignore=shutil.ignore_patterns("seams.toml"))
    (root / "pyproject.toml").write_text(COMMAND_MODEL)
    monkeypatch.chdir(root)
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(codeseams.cli, "load_model", lambda config: Prompts(config, [], sent))
    return root


def test_saved_questions_anchored_in_tests_are_written_again_with_a_message(shop: Path, capsys) -> None:
    assert run(["score", "--format", "json"]) is ExitCode.CLEAN
    capsys.readouterr()
    saved = json.loads((shop / QUESTIONS).read_text())
    saved["questions"][0].update(answer_file="tests/test_report.py", definition="test_report")
    (shop / QUESTIONS).write_text(json.dumps(saved))

    assert run(["score", "--format", "json"]) is ExitCode.CLEAN
    err = capsys.readouterr().err
    assert "1 saved question points at test files" in err and "include_tests = true" in err
    redone = json.loads((shop / QUESTIONS).read_text())["questions"]
    assert not any(question["answer_file"].startswith("tests/") for question in redone)
