"""Test the predicted score of a plan on held-out questions, with stub models and no network."""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import statistics
import time
from pathlib import Path

import pytest

import codeseams.cli
import codeseams.planning.predict
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.model_rules.settings import load_settings
from codeseams.planning.plan import definitions_in
from codeseams.planning.plan_check import Module
from codeseams.planning.predict import (
    PredictError,
    gap_interval,
    planned_layout,
    predict,
    render,
    shared_questions,
    verdict,
)
from codeseams.scoring.score import score_project, source_files, split_questions


def _function(name: str, body_lines: int) -> str:
    """Return one function with a known number of lines."""
    return f"def {name}():\n" + "".join(f"    step_{index} = {index}\n" for index in range(body_lines - 2)) + \
        "    return 0\n"


FILES = {
    "pkg/__init__.py": '"""Hold the package."""\n',
    "pkg/store.py": '"""Keep records on disk."""\n\n' + _function("save_record", 12) + "\n" +
    _function("load_record", 8) + "\n" + _function("drop_record", 5),
    "pkg/web.py": '"""Answer page requests."""\n\n' + _function("show_page", 20) + "\n" + _function("show_login", 6),
    "pkg/tally.py": '"""Add up totals for reports."""\n\nLIMIT = 3\n\n' + _function("sum_rows", 9),
}


class Stub:
    """Write one unique question per drawn file, and open files in the order they are listed."""

    name = "stub"

    def __init__(self) -> None:
        self.calls = 0
        self.writes = 0
        self.jobs = 0
        self.prompts: list[str] = []

    def complete(self, messages: list[dict[str, str]], **_: object) -> str:
        """Answer a question-writing prompt or a guessing prompt."""
        self.calls += 1
        content = messages[-1]["content"]
        self.prompts.append(content)
        if content.startswith("Write "):
            self.writes += 1
            count = int(content.split()[1])
            names = json.loads(content.partition("\nDEFINITIONS\n")[2].partition("\nSOURCE\n")[0])
            start, self.jobs = self.jobs, self.jobs + count
            return json.dumps({"questions": [
                {"question": f"Where is job number {index} handled?", "definition": names[index % len(names)]}
                for index in range(start, start + count)
            ]})
        tree = content.partition("\nFILES\n")[2].partition("\nQUESTION\n")[0]
        return json.dumps({"files": [int(line.partition(" ")[0]) for line in tree.splitlines()]})


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    """Write the fixture repo with a stub model configured, and work inside it."""
    for name, text in FILES.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    (tmp_path / "pyproject.toml").write_text('[tool.seams.model]\nprovider = "command"\nargv = ["stub"]\n')
    stub = Stub()
    monkeypatch.setattr(codeseams.cli, "load_model", lambda _: stub)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _modules(root: Path) -> list[Module]:
    """Put each file's definitions in one module, with store and tally merged."""
    members: dict[str, list[str]] = {"storage": [], "pages": []}
    for item in definitions_in(root, load_settings(root)):
        members["pages" if item.path == "pkg/web.py" else "storage"].append(item.identifier)
    return [Module("storage", "Keep records and totals.", tuple(members["storage"])),
            Module("pages", "Answer page requests.", tuple(members["pages"]))]


def _tree_hash(root: Path) -> str:
    """Hash every path and file in the tree, so any added, removed or changed file shows. Seams's record of the
    tokens it used is left out."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if ".seams" in path.parts and (path.name == ".seams" or "local" in path.parts):
            continue
        digest.update(path.relative_to(root).as_posix().encode())
        if path.is_file():
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _plan_file(root: Path, modules: list[Module]) -> None:
    """Write a plan file by hand, as a developer would after editing it."""
    lines = ["version = 1", "seed = 0"]
    for module in modules:
        members = ", ".join(f'"{member}"' for member in module.members)
        lines += ["", "[[module]]", f'name = "{module.name}"', f'purpose = "{module.purpose}"', f"members = [{members}]"]
    (root / "seams.plan.toml").write_text("\n".join(lines) + "\n")


def test_prediction_scores_both_layouts_on_the_same_held_out_questions(project: Path) -> None:
    """Today's numbers equal seams score's, and the planned ones are labelled predicted."""
    stub = Stub()
    settings = load_settings(project)

    report = predict(project, definitions_in(project, settings), _modules(project), stub, stub, seed=3)
    measured = score_project(project, Stub(), Stub(), seed=3)

    assert report["held_out_count"] == 30 == measured["question_count"]
    for key in ("median_lines_read", "first_file_share", "missed_share"):
        assert report["current"][key] == measured[key]
    assert report["planned"]["predicted"] is True
    assert [item["question"] for item in report["questions"]] == [item["question"] for item in measured["questions"]]
    assert {item["planned_file"] for item in report["questions"]} <= {"pkg/storage.py", "pkg/pages.py"}


def test_lines_read_and_right_first_time_follow_the_score_definitions(project: Path) -> None:
    """Lines read sums the files opened up to the right one, and right first time means the top file holds it."""
    settings = load_settings(project)
    modules = _modules(project)
    report = predict(project, definitions_in(project, settings), modules, Stub(), Stub())
    planned, _ = planned_layout(list(source_files(project)), definitions_in(project, settings), modules)
    sizes = {file.path: file.lines for file in planned}
    order = [file.path for file in planned]

    for item in report["questions"]:
        opened = order[:order.index(item["planned_file"]) + 1]
        assert item["planned_lines_read"] == sum(sizes[path] for path in opened)
        assert item["planned_first_file_right"] is (opened == [item["planned_file"]])
    reads = [item["planned_lines_read"] for item in report["questions"]]
    assert report["planned"]["median_lines_read"] == statistics.median(reads)
    firsts = [item["planned_first_file_right"] for item in report["questions"]]
    assert report["planned"]["first_file_share"] == sum(firsts) / len(firsts)


def test_planned_files_keep_untouched_files_and_conserve_lines(project: Path) -> None:
    """Files with no planned definition stay, and the planned modules carry their files' imports and blanks."""
    settings = load_settings(project)
    files = list(source_files(project))
    planned, home = planned_layout(files, definitions_in(project, settings), _modules(project))

    assert [file.path for file in planned] == ["pkg/__init__.py", "pkg/pages.py", "pkg/storage.py"]
    assert sum(file.lines for file in planned) == sum(file.lines for file in files)
    assert home["pkg/tally.py::LIMIT"] == "pkg/storage.py"
    assert next(file for file in planned if file.path == "pkg/pages.py").purpose == "Answer page requests."


def test_prediction_set_shares_no_question_with_the_planning_set(project: Path, monkeypatch) -> None:
    """The split keeps the sets apart by id and by text, and a planted duplicate stops the prediction."""
    questions = [{"id": f"q{index}", "question": f"How does part {index} work?"} for index in range(1, 21)]
    questions.append({"id": "q21", "question": "  HOW does part 1   work?"})
    planning, held_out = split_questions(questions, seed=0)
    assert shared_questions(planning, held_out) == []
    assert "q1" in {item["id"] for item in held_out}  # Seed 0 holds q1 out, so its copy q21 must leave planning.
    assert "q21" not in {item["id"] for item in planning + held_out}
    assert len(planning) + len(held_out) == len(questions) - 1

    assert shared_questions([{"id": "q9", "question": "Where are totals added?"}],
                            [{"id": "q2", "question": "where are  TOTALS added?"}]) == ["q2"]
    assert shared_questions([{"id": "q2", "question": "One?"}], [{"id": "q2", "question": "Two?"}]) == ["q2"]

    def planted(items: list[dict[str, str]], seed: int) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        return items[1:], items[:2]

    monkeypatch.setattr(codeseams.planning.predict, "split_questions", planted)
    settings = load_settings(project)
    with pytest.raises(PredictError, match="also a planning question"):
        predict(project, definitions_in(project, settings), _modules(project), Stub(), Stub())


def test_report_lists_no_held_out_id_among_planning_questions(project: Path) -> None:
    """The report counts the planning questions and says none of them is scored."""
    settings = load_settings(project)
    report = predict(project, definitions_in(project, settings), _modules(project), Stub(), Stub())

    assert report["shared_question_count"] == 0
    assert report["planning_count"] == 70
    assert "None of them is one of the 70 planning questions." in render(report)[0]


def test_gap_interval_resamples_paired_questions_1000_times_with_a_fixed_seed() -> None:
    """The interval is the 5th to 95th percentile of 1,000 paired resampled gaps, the same on every run."""
    current = [120, 40, 300, 75, 60, 220, 90, 15, 400, 33, 150, 10]
    planned = [100, 60, 200, 80, 20, 210, 95, 30, 380, 25, 160, 12]

    first = gap_interval(current, planned)
    assert first == gap_interval(current, planned)

    randomizer = random.Random(codeseams.planning.predict.RESAMPLE_SEED)
    gaps = []
    for _ in range(1000):
        picks = randomizer.choices(range(len(current)), k=len(current))
        gaps.append(statistics.median(current[i] for i in picks) - statistics.median(planned[i] for i in picks))
    cuts = statistics.quantiles(gaps, n=20, method="inclusive")
    assert first == (cuts[0], cuts[-1])
    assert codeseams.planning.predict.RESAMPLES == 1000


def test_no_clear_difference_is_said_with_the_interval_in_lines() -> None:
    """An interval holding zero says so in lines. One that excludes zero says how many lines the plan saves."""
    low, high = gap_interval([10, 50, 90, 30, 70], [50, 10, 30, 90, 70])
    assert low <= 0 <= high
    text = verdict({"interval": [low, high], "clear": False, "median_lines_saved": 0})
    assert text.startswith("No clear difference.")
    assert f"from {low:,.0f} to {high:,.0f} lines" in text

    low, high = gap_interval([400] * 12, [100] * 12)
    assert (low, high) == (300, 300)
    clear = verdict({"interval": [low, high], "clear": True, "median_lines_saved": 300})
    assert clear == ("The plan is predicted to save about 300 lines read in the median. "
                     "The 90% interval for lines saved runs from 300 to 300 lines.")


def test_score_command_shows_both_layouts_side_by_side(project: Path, capsys) -> None:
    """seams plan --score prints current and planned numbers in two columns, the planned ones marked predicted."""
    _plan_file(project, _modules(project))

    assert run(["plan", "--score"]) is ExitCode.CLEAN
    lines = capsys.readouterr().out.splitlines()

    header = next(line for line in lines if "Current layout" in line)
    assert "Planned layout (predicted)" in header
    median = next(line for line in lines if line.startswith("Median lines read"))
    first = next(line for line in lines if line.startswith("Right first time"))
    assert len(median.split()) == 5 and len(first.split()) == 5
    assert any(line.startswith(("No clear difference.", "The plan is predicted to")) for line in lines)
    assert all(":" not in line and "—" not in line for line in lines)


def test_score_command_changes_no_file(project: Path, capsys) -> None:
    """Hashing the whole tree, plan file included, before and after gives the same digest."""
    _plan_file(project, _modules(project))
    before = _tree_hash(project)

    assert run(["plan", "--score", "--json"]) is ExitCode.CLEAN
    report = json.loads(capsys.readouterr().out)

    assert report["prediction"]["planned"]["predicted"] is True
    assert _tree_hash(project) == before
    assert [path.name for path in (project / ".seams").iterdir()] == ["local"]  # the record of the tokens used


def test_fresh_plan_shows_the_prediction_and_writes_only_the_plan_and_what_it_saves(project: Path, capsys) -> None:
    """seams plan predicts the score of the plan it writes. Only seams.plan.toml and .seams are new."""
    before = _tree_hash(project)

    assert run(["plan", "--json"]) is ExitCode.CLEAN
    report = json.loads(capsys.readouterr().out)

    assert report["prediction"]["held_out_count"] == 30
    saved = json.loads((project / ".seams" / "questions.json").read_text())
    assert saved["seed"] == 0 and len(saved["questions"]) == 100
    guesses = json.loads((project / ".seams" / "guesses.json").read_text())
    assert len(guesses["results"]) == 30
    (project / "seams.plan.toml").unlink()
    (project / ".seams" / "questions.json").unlink()
    (project / ".seams" / "guesses.json").unlink()
    shutil.rmtree(project / ".seams" / "local")
    (project / ".seams").rmdir()
    assert _tree_hash(project) == before


def test_score_reuses_saved_questions_and_todays_guesses(project: Path, capsys, monkeypatch) -> None:
    """After seams plan, --score writes no question and guesses only the planned layout, with the same numbers."""
    _plan_file(project, _modules(project))
    assert run(["plan", "--score", "--json"]) is ExitCode.CLEAN
    first = capsys.readouterr()
    unsaved = json.loads(first.out)["prediction"]
    assert "No saved questions fit this code" in first.err
    (project / "seams.plan.toml").rename(project / "edited.toml")
    assert run(["plan"]) is ExitCode.CLEAN
    capsys.readouterr()
    before = _tree_hash(project)
    stub = Stub()
    monkeypatch.setattr(codeseams.cli, "load_model", lambda _: stub)

    assert run(["plan", "--score", "--plan", "edited.toml", "--json"]) is ExitCode.CLEAN
    saved = json.loads(capsys.readouterr().out)["prediction"]

    assert (stub.writes, stub.calls) == (0, 30)
    assert saved["current_reused"] is True and unsaved["current_reused"] is False
    assert saved["current"] == unsaved["current"] and saved["planned"] == unsaved["planned"]
    assert _tree_hash(project) == before


@pytest.mark.parametrize("change", ["model", "purpose"])
def test_saved_guesses_are_not_reused_after_the_model_or_a_purpose_changes(
    project: Path, capsys, monkeypatch, change: str,
) -> None:
    """Today's guesses are asked again when the guess model or what it reads has changed."""
    assert run(["plan"]) is ExitCode.CLEAN
    capsys.readouterr()
    stub = Stub()
    if change == "model":
        stub.name = "another-stub"
    else:
        tally = project / "pkg" / "tally.py"
        tally.write_text(tally.read_text().replace("Add up totals for reports.", "Count totals for reports."))
    monkeypatch.setattr(codeseams.cli, "load_model", lambda _: stub)

    assert run(["plan", "--score", "--json"]) is ExitCode.CLEAN

    assert json.loads(capsys.readouterr().out)["prediction"]["current_reused"] is False
    assert (stub.writes, stub.calls) == (0, 2 * 30)


def test_score_says_when_saved_questions_no_longer_fit_the_code(project: Path, capsys) -> None:
    """A saved question whose definition has gone is not trusted. The plan model writes fresh ones and says so."""
    assert run(["plan"]) is ExitCode.CLEAN
    capsys.readouterr()
    store = project / "pkg" / "store.py"
    store.write_text(store.read_text().replace("def drop_record", "def remove_record"))
    (project / "seams.plan.toml").write_text(
        (project / "seams.plan.toml").read_text().replace("drop_record", "remove_record"))

    assert run(["plan", "--score"]) is ExitCode.CLEAN

    assert "No saved questions fit this code" in capsys.readouterr().err


def test_score_reflects_a_hand_edit(project: Path, capsys) -> None:
    """Moving one definition to another module changes the planned numbers, and today's stay the same."""
    modules = _modules(project)
    _plan_file(project, modules)
    assert run(["plan", "--score", "--json"]) is ExitCode.CLEAN
    first = json.loads(capsys.readouterr().out)["prediction"]

    moved = "pkg/web.py::show_page"
    edited = [Module("storage", modules[0].purpose, (*modules[0].members, moved)),
              Module("pages", modules[1].purpose, tuple(item for item in modules[1].members if item != moved))]
    _plan_file(project, edited)
    assert run(["plan", "--score", "--json"]) is ExitCode.CLEAN
    second = json.loads(capsys.readouterr().out)["prediction"]

    assert second["current"] == first["current"]
    assert second["planned"] != first["planned"]
    assert any(item["planned_file"] == "pkg/storage.py" for item in second["questions"]
               if item["current_file"] == "pkg/web.py")


@pytest.mark.parametrize("change", ["twice", "unknown", "missing"])
def test_score_refuses_a_plan_that_misplaces_code(project: Path, capsys, change: str) -> None:
    """A definition listed twice, one the code lacks, or one left out exits 1 with a message and no model call."""
    modules = _modules(project)
    members = list(modules[1].members)
    if change == "twice":
        members.append(modules[0].members[0])
    elif change == "unknown":
        members.append("pkg/web.py::no_such_thing")
    else:
        members.pop()
    _plan_file(project, [modules[0], Module("pages", modules[1].purpose, tuple(members))])

    assert run(["plan", "--score"]) is ExitCode.PROBLEMS_FOUND
    out = capsys.readouterr().out
    assert {"twice": "is duplicated", "unknown": "is unknown", "missing": "is missing"}[change] in out
    assert "cannot be scored" in out


def test_score_needs_a_model_and_a_readable_plan(project: Path, capsys) -> None:
    """With no model, or a plan that is not TOML, the command stops with exit 2."""
    (project / "seams.plan.toml").write_text("version = [\n")
    assert run(["plan", "--score"]) is ExitCode.TOOL_ERROR
    assert "not valid TOML" in capsys.readouterr().err

    _plan_file(project, _modules(project))
    (project / "pyproject.toml").write_text("")
    assert run(["plan", "--score"]) is ExitCode.TOOL_ERROR
    assert "needs a model" in capsys.readouterr().err


def test_few_held_out_questions_are_called_rough() -> None:
    """Below 20 held-out questions the output warns that the prediction is rough."""
    report = {
        "held_out_count": 3, "planning_count": 7,
        "current": {"median_lines_read": 40, "first_file_share": 0.5},
        "planned": {"median_lines_read": 20.5, "first_file_share": 1.0},
        "gap": {"interval": [-5, 30], "clear": False, "median_lines_saved": 19.5},
    }
    lines = render(report)
    assert lines[-1] == "Only 3 held-out questions, so treat this prediction as rough."
    assert "20.5" in next(line for line in lines if line.startswith("Median lines read"))


# The two reference laptops of docs/DEFAULTS.md item 10 with the smallest and largest model the PRD names, 4-bit
# through Ollama, rounded down. Prompt tokens read per second, then answer tokens written per second. Ollama keeps
# the previous prompt's cache, so only the part after the shared opening is read again.
LAPTOPS = {
    "apple-16gb-4b": (400, 25),
    "apple-16gb-12b": (150, 10),
    "x86-4core-16gb-no-gpu-4b": (50, 8),
    "x86-4core-16gb-no-gpu-12b": (15, 3),
}
# Each guess names up to ten files by their number in the prompt. A 12B model on the x86 laptop with no GPU still goes
# over 5 minutes, mostly reading the prompts. strict=True makes it fail when it fits.
TOO_SLOW = {"x86-4core-16gb-no-gpu-12b"}


def tokens(text: str) -> int:
    """Count tokens cautiously. A word, a digit or another mark is one each, the way small models split paths."""
    return len(re.findall(r"[A-Za-z]+|[0-9]|[^\sA-Za-z0-9]", text))


def _laptop_cases() -> list:
    """Return one case per laptop and model, the ones over 5 minutes marked as known to fail."""
    reason = "this laptop and model are too slow for 5 minutes, see TOO_SLOW"
    return [pytest.param(name, marks=pytest.mark.xfail(strict=True, reason=reason)) if name in TOO_SLOW else name
            for name in LAPTOPS]


class LaptopClock(Stub):
    """Answer like Stub with ten ranked files, and add up the seconds a local model on a laptop would spend."""

    def __init__(self, prompt_speed: float, answer_speed: float) -> None:
        super().__init__()
        self.prompt_speed = prompt_speed
        self.answer_speed = answer_speed
        self.prompt_seconds = 0.0
        self.answer_seconds = 0.0
        self.previous = ""

    @property
    def seconds(self) -> float:
        """Return the model's whole time so far."""
        return self.prompt_seconds + self.answer_seconds

    def complete(self, messages: list[dict[str, str]], **options: object) -> str:
        """Answer, then charge the unread part of the prompt and the answer at laptop speed."""
        answer = super().complete(messages, **options)
        prompt = messages[-1]["content"]
        if not prompt.startswith("Write "):
            answer = json.dumps({"files": json.loads(answer)["files"][:10]})
        unread = prompt[len(os.path.commonprefix([prompt, self.previous])):]
        self.previous = prompt
        self.prompt_seconds += tokens(unread) / self.prompt_speed
        self.answer_seconds += tokens(answer) / self.answer_speed
        return answer


def _fifty_thousand_lines(root: Path) -> None:
    """Write 400 files of about 126 lines in 20 folders, about 50,000 lines in all."""
    for number in range(400):
        folder = root / f"area{number % 20}"
        folder.mkdir(exist_ok=True)
        text = f'"""Part {number} of the system."""\n\n' + "\n".join(
            _function(f"task_{number}_{index}", 24) for index in range(5))
        (folder / f"part{number}.py").write_text(text)
    assert 49_000 <= sum(path.read_text().count("\n") for path in root.rglob("*.py")) <= 51_000
    (root / "pyproject.toml").write_text('[tool.seams.model]\nprovider = "command"\nargv = ["stub"]\n')


def _pairs_of_files(root: Path) -> list[Module]:
    """Plan 200 modules by hand, each joining two neighbouring files of one folder."""
    members: dict[str, list[str]] = {}
    for item in definitions_in(root, load_settings(root)):
        number = int(item.path.rpartition("part")[2].removesuffix(".py"))
        members.setdefault(f"{item.path.partition('/')[0]}_jobs_{number // 40}", []).append(item.identifier)
    return [Module(name, f"Run the jobs of group {name}.", tuple(found)) for name, found in sorted(members.items())]


@pytest.mark.parametrize("laptop", _laptop_cases())
def test_score_on_a_50000_line_repo_fits_5_minutes_at_laptop_model_speed(
    tmp_path: Path, monkeypatch, capsys, laptop: str,
) -> None:
    """After seams plan saved its work and the plan was edited by hand, --score on 50,000 lines makes 30 calls.

    The questions and today's guesses are reused, so only the planned layout is guessed.

    The tool's own time is measured. The model's time is added up at each reference laptop's speed above. Together
    they stay under 5 minutes. scripts/time_plan_score.py confirms the speeds with a real model on each laptop.
    """
    _fifty_thousand_lines(tmp_path)
    monkeypatch.setattr(codeseams.cli, "load_model", lambda _: Stub())
    monkeypatch.chdir(tmp_path)
    assert run(["plan"]) is ExitCode.CLEAN
    capsys.readouterr()
    _plan_file(tmp_path, _pairs_of_files(tmp_path))
    clock = LaptopClock(*LAPTOPS[laptop])
    monkeypatch.setattr(codeseams.cli, "load_model", lambda _: clock)

    start = time.perf_counter()
    assert run(["plan", "--score"]) is ExitCode.CLEAN
    elapsed = time.perf_counter() - start

    assert (clock.writes, clock.calls) == (0, 30)
    assert "Planned layout (predicted)" in capsys.readouterr().out
    assert elapsed < 20, f"the tool alone took {elapsed:.1f} seconds"
    assert elapsed + clock.seconds < 300, (f"{laptop}: {elapsed:.0f} s in the tool, {clock.prompt_seconds:.0f} s "
                                           f"reading prompts and {clock.answer_seconds:.0f} s writing answers")
