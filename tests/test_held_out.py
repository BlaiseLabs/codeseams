"""Test the questions kept aside for an honest score. Saved split, own number, and never read to plan."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from model_servers import FIXTURES
from test_plan_guess_models import Logged, kind

import codeseams.cli
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import NodeMissing, find_node
from codeseams.scoring.score import held_out_count, split_questions

COMMAND_MODEL = '[tool.seams.model]\nprovider = "command"\nargv = ["fake-model"]\n'
QUESTIONS = Path(".seams") / "questions.json"
PLANNING_JOBS = ("write questions", "name modules", "rename modules")


class Prompts(Logged):
    """The logging stub, keeping each prompt with the job it was sent for, which is its purpose tag."""

    def __init__(self, config: dict, log: list[tuple[str, str]], prompts: list[tuple[str, str]]) -> None:
        super().__init__(config, log)
        self.prompts = prompts

    def complete(self, messages: list[dict[str, str]], **options: object) -> str:
        for message in messages:
            self.prompts.append((kind(messages[-1]["content"]), message["content"]))
        return super().complete(messages, **options)


@pytest.fixture
def prompts(monkeypatch) -> list[tuple[str, str]]:
    """Build every model through the stub, which logs each prompt with the job it was sent for."""
    log: list[tuple[str, str]] = []
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(codeseams.cli, "load_model", lambda config: Prompts(config, log, sent))
    return sent


def _python(root: Path) -> Path:
    shutil.copytree(FIXTURES / "alone_py", root, ignore=shutil.ignore_patterns("seams.toml"))
    (root / "pyproject.toml").write_text(COMMAND_MODEL)
    return root


def _javascript(root: Path) -> Path:
    try:
        find_node()
    except NodeMissing as error:
        pytest.skip(str(error))
    shutil.copytree(FIXTURES / "js_plan", root)
    (root / "seams.toml").write_text(COMMAND_MODEL.replace("[tool.seams.model]", "[model]"))
    return root


@pytest.fixture(params=["python", "javascript"])
def repo(request, tmp_path: Path, monkeypatch) -> Path:
    """A Python repo and a JavaScript/TypeScript repo, each with the command model set, as the working folder."""
    root = (_python if request.param == "python" else _javascript)(tmp_path / "repo")
    monkeypatch.chdir(root)
    return root


def _run(arguments: list[str], capsys) -> str:
    code = run(arguments)
    out, err = capsys.readouterr()
    assert code is ExitCode.CLEAN, err
    return out


def _saved(root: Path) -> dict:
    return json.loads((root / QUESTIONS).read_text())


def _held_out_ids(saved: dict) -> list[str]:
    return [question["id"] for question in saved["questions"] if question["held_out"]]


def _writes(prompts: list[tuple[str, str]]) -> int:
    return sum(job == "write questions" for job, _ in prompts)


# Criterion 1. 30 percent, and at least 10, held out with a fixed seed. Saved, reused, and written again on asking.


@pytest.mark.parametrize(("total", "held"), [(5, 5), (10, 10), (14, 10), (33, 10), (34, 10), (35, 11), (36, 11),
                                             (45, 14), (100, 30), (101, 30)])
def test_thirty_percent_rounded_half_up_and_at_least_ten_are_held_out(total: int, held: int) -> None:
    assert held_out_count(total) == held


def test_the_same_seed_gives_the_same_split_and_another_seed_another() -> None:
    questions = [{"id": f"q{index}", "question": f"Where is part {index} handled?"} for index in range(1, 41)]
    planning, held_out = split_questions(questions, 7)
    assert len(held_out) == 12 and len(planning) == 28
    assert split_questions(questions, 7) == (planning, held_out)
    assert split_questions(questions, 8)[1] != held_out
    assert not {item["id"] for item in planning} & {item["id"] for item in held_out}


def test_score_saves_every_question_and_the_split_and_reuses_them(repo: Path, prompts, capsys) -> None:
    first = json.loads(_run(["score", "--format", "json"], capsys))
    saved = _saved(repo)
    total = len(saved["questions"])
    held = _held_out_ids(saved)
    assert saved["seed"] == 0 and total >= 30
    assert len(held) == saved["held_out_count"] == held_out_count(total)
    assert sorted(item["id"] for item in first["questions"]) == sorted(held)
    writes = _writes(prompts)
    assert writes > 0

    second = json.loads(_run(["score", "--format", "json"], capsys))
    assert _writes(prompts) == writes, "a later run must reuse the saved questions, not write them again"
    assert _saved(repo) == saved
    assert second["held_out_score"] == first["held_out_score"]
    assert next(item for item in second["models"] if item["step"] == "plan")["saved_in"] == QUESTIONS.as_posix()


def test_a_later_run_keeps_the_saved_split_even_when_it_was_edited(repo: Path, prompts, capsys) -> None:
    _run(["score", "--format", "json"], capsys)
    saved = _saved(repo)
    moved = [question["id"] for question in saved["questions"] if not question["held_out"]][:3]
    for question in saved["questions"]:
        question["held_out"] = question["id"] in moved
    (repo / QUESTIONS).write_text(json.dumps(saved))
    report = json.loads(_run(["score", "--format", "json"], capsys))
    assert sorted(item["id"] for item in report["questions"]) == sorted(moved)


def test_new_questions_writes_the_questions_and_split_again(repo: Path, prompts, capsys) -> None:
    _run(["score", "--format", "json"], capsys)
    path = repo / QUESTIONS
    path.write_text(path.read_text().replace("How does case", "Where does case"))
    writes = _writes(prompts)
    _run(["score", "--format", "json", "--new-questions"], capsys)
    assert _writes(prompts) > writes
    saved = _saved(repo)
    assert all(question["question"].startswith("How does case") for question in saved["questions"])
    assert len(_held_out_ids(saved)) == held_out_count(len(saved["questions"]))


def test_plan_and_baseline_take_new_questions_too(repo: Path, prompts, capsys) -> None:
    _run(["plan", "--json"], capsys)
    assert QUESTIONS.as_posix() and (repo / QUESTIONS).exists()
    writes = _writes(prompts)
    _run(["plan", "--json", "--force"], capsys)
    assert _writes(prompts) == writes
    _run(["plan", "--json", "--force", "--new-questions"], capsys)
    assert _writes(prompts) > writes
    writes = _writes(prompts)
    _run(["baseline", "--format", "json"], capsys)
    assert _writes(prompts) == writes
    _run(["baseline", "--format", "json", "--new-questions"], capsys)
    assert _writes(prompts) > writes


def test_questions_whose_code_has_gone_are_written_again(repo: Path, prompts, capsys) -> None:
    _run(["score", "--format", "json"], capsys)
    saved = _saved(repo)
    saved["questions"][0]["definition"] = "no_such_definition_anywhere"
    (repo / QUESTIONS).write_text(json.dumps(saved))
    writes = _writes(prompts)
    _run(["score", "--format", "json"], capsys)
    assert _writes(prompts) > writes and all(
        question["definition"] != "no_such_definition_anywhere" for question in _saved(repo)["questions"])


# Criterion 2. The terminal, the JSON and the HTML show the held-out score as its own number, next to planning's.


def test_every_output_shows_the_held_out_score_next_to_the_planning_score(repo: Path, prompts, capsys) -> None:
    report = json.loads(_run(["score", "--format", "json"], capsys))
    saved = _saved(repo)
    held, planning = report["held_out_score"], report["planning_score"]
    assert held["asked_question_count"] == saved["held_out_count"]
    assert planning["asked_question_count"] == len(saved["questions"]) - saved["held_out_count"]
    assert held["median_lines_read"] == report["median_lines_read"]
    for score in (held, planning):
        assert {"median_lines_read", "first_file_share", "missed_share", "question_count"} <= set(score)

    out = _run(["score"], capsys)
    lines = out.splitlines()
    held_line = next(index for index, line in enumerate(lines) if line.startswith("Held-out score: "))
    assert lines[held_line + 1].startswith("Planning score: ")
    assert (f"median lines read {held['median_lines_read']}, first file right {held['first_file_share']:.1%}, on "
            f"{held['question_count']} held-out questions kept aside from planning.") in lines[held_line]
    assert f"on {planning['question_count']} planning questions." in lines[held_line + 1]

    html = (repo / "seams-report.html").read_text()
    assert f"Held-out score, median lines read {held['median_lines_read']}" in html
    assert f"Planning score, median lines read {planning['median_lines_read']}" in html
    assert html.index("Held-out score") < html.index("Planning score")


# Criteria 3 and 4. Held-out questions are read only to score. Proposals never change, and no planning prompt holds one.


def _plan_runs(root: Path, prompts: list[tuple[str, str]], capsys) -> list[tuple[str, dict, str]]:
    """Plan with the held-out entries as saved, deleted, replaced by other text, and with no questions at all."""
    _run(["plan", "--json"], capsys)
    saved = _saved(root)
    variants = {
        "saved": saved,
        "deleted": {**saved, "questions": [q for q in saved["questions"] if not q["held_out"]]},
        "replaced": {**saved, "questions": [{**q, "question": f"Where is the other thing number {q['id']}?"}
                                            if q["held_out"] else q for q in saved["questions"]]},
        "emptied": {**saved, "questions": []},
    }
    runs = []
    for label, content in variants.items():
        (root / QUESTIONS).write_text(json.dumps(content))
        prompts.clear()
        report = json.loads(_run(["plan", "--json", "--force"], capsys))
        runs.append((label, report, (root / "seams.plan.toml").read_text()))
    return runs


def test_plan_proposals_are_identical_whatever_the_held_out_entries_hold(repo: Path, prompts, capsys) -> None:
    runs = _plan_runs(repo, prompts, capsys)
    label, first, text = runs[0]
    assert first["modules"] and first["status"] == "The model named and described the modules."
    for other_label, report, other_text in runs[1:]:
        assert other_text == text, f"seams.plan.toml differs between {label} and {other_label}"
        assert report["modules"] == first["modules"] and report["layout"] == first["layout"]


def test_no_held_out_text_reaches_a_prompt_that_proposes_or_names_modules(repo: Path, prompts, capsys) -> None:
    _run(["plan", "--json"], capsys)
    saved = _saved(repo)
    for question in saved["questions"]:
        if question["held_out"]:
            question["question"] = f"Where is the sealed marker zq{question['id']} handled?"
    (repo / QUESTIONS).write_text(json.dumps(saved))
    prompts.clear()
    _run(["plan", "--json", "--force"], capsys)
    marker_texts = [q["question"] for q in saved["questions"] if q["held_out"]]
    jobs = {job for job, _ in prompts}
    assert {"name modules", "guess"} <= jobs
    for job, prompt in prompts:
        if job in PLANNING_JOBS:
            assert "sealed marker" not in prompt, f"held-out text reached a {job} prompt"
    guessed = "\n".join(prompt for job, prompt in prompts if job == "guess")
    assert all(text in guessed for text in marker_texts), "held-out questions are still used to score"
    assert "sealed marker" not in (repo / "seams.plan.toml").read_text()
