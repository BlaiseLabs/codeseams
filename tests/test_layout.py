"""Test the side-by-side view of today's files and the planned modules printed by seams plan."""

import json
import re
from pathlib import Path

import pytest
import tomllib
from model_servers import fake

import codeseams.cli
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.planning.layout import WIDTH, layout, render
from codeseams.planning.plan import definitions_in
from codeseams.model_rules.settings import load_settings

LONG_PATH = (
    "a_very_long_directory_name_for_testing/another_quite_long_directory_name/"
    "an_extremely_long_module_file_name_that_needs_cutting_short.py"
)
LONG_PURPOSE = (
    "Reads the settings file from the project root, checks every key against the known list of options, "
    "fills in the defaults and reports each mistake in plain words."
)
FILES = {
    "app.py": "# Entry point.\n\ndef first():\n    return 1\n\n\ndef second():\n    return first()\n",
    "pkg/tools.py": 'class Box:\n    """A box."""\n\n    size = 1\n\n\nLIMIT = 3',
    LONG_PATH: "VALUE = 1\n",
}


class Labeller:
    """Name each module it is shown, giving the first one a long purpose."""

    name = "stub"

    def complete(self, messages: list[dict[str, str]], **_: object) -> str:
        prompt = messages[0]["content"]
        if "\nDEFINITIONS\n" in prompt:  # The plan's prediction writes questions, then guesses.
            return fake.plan_answer(prompt, 1000000)
        if "\nFILES\n" in prompt:
            return '{"files": [1]}'
        count = messages[-1]["content"].count("'members'")
        modules = [{"name": f"group_{index}", "purpose": "Holds one small piece."} for index in range(count)]
        if modules:  # A question-writing prompt has no members, so it gets no modules back.
            modules[0]["purpose"] = LONG_PURPOSE
        return json.dumps({"modules": modules})


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    """Write the fixture repo, configure the stub model and work inside it."""
    for name, text in FILES.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    (tmp_path / "pyproject.toml").write_text('[tool.seams.model]\nprovider = "command"\nargv = ["stub"]\n')
    monkeypatch.setattr(codeseams.cli, "load_model", lambda _: Labeller())
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _plan_text(capsys, *arguments: str) -> list[str]:
    """Run seams plan and return its printed lines."""
    assert run(["plan", *arguments]) is ExitCode.CLEAN
    return capsys.readouterr().out.splitlines()


def _columns(lines: list[str]) -> tuple[list[str], list[str]]:
    """Split the side-by-side rows into the left and right columns."""
    rows = [line for line in lines if " | " in line]
    left = [line.partition(" | ")[0].rstrip() for line in rows]
    right = [line.partition(" | ")[2] for line in rows]
    return left, right


def _counted(column: list[str]) -> list[tuple[str, int]]:
    """Return the label and line count of each tree row that ends in a count."""
    rows = [re.fullmatch(r"(.*\S) +([\d,]+)", text) for text in column[2:]]
    return [(match[1].strip(), int(match[2].replace(",", ""))) for match in rows if match]


def _shown(label: str, name: str) -> bool:
    """Say whether a printed label is the name, or the name cut short with an ellipsis."""
    return label == name or (label.endswith("…") and name.startswith(label[:-1]))


def test_each_planned_module_shows_its_name_purpose_and_line_count(project: Path, capsys) -> None:
    """Every module has a row with its name and lines, and its whole purpose follows below it."""
    _, right = _columns(_plan_text(capsys))
    plan = tomllib.loads((project / "seams.plan.toml").read_text())
    sizes = {item.identifier: item.lines for item in definitions_in(project, load_settings(project))}

    assert len(plan["module"]) >= 2
    for module in plan["module"]:
        lines = sum(sizes[member] for member in module["members"])
        row = next(index for index, text in enumerate(right) if text.split()[:1] == [module["name"]])
        assert right[row].split()[-1] == str(lines)
        following = []
        for text in right[row + 1:]:
            if not text.startswith("  "):
                break
            following.append(text.strip())
        assert " ".join(following) == module["purpose"]


def test_each_file_shows_its_physical_line_count(project: Path, capsys) -> None:
    """Every file appears under its folder with all its lines counted, blanks and comments included."""
    left, _ = _columns(_plan_text(capsys))
    rows = _counted(left)

    assert "pkg/" in left
    assert len(rows) == len(FILES)
    for name, text in FILES.items():
        assert [count for label, count in rows if _shown(label, Path(name).name)] == [len(text.splitlines())]
    assert ("app.py", 8) in rows and ("tools.py", 7) in rows


def test_output_fits_in_120_columns_with_long_paths_and_purposes(project: Path, capsys) -> None:
    """No printed line is wider than 120 characters, and a cut name still shows its line count."""
    lines = _plan_text(capsys)
    left, right = _columns(lines)

    assert max(len(line) for line in lines) <= WIDTH
    cut = [label for label, _ in _counted(left) if label.endswith("…")]
    assert cut and ("…", 1) not in _counted(left)
    assert [count for label, count in _counted(left) if _shown(label, Path(LONG_PATH).name)] == [1]
    assert any(line.endswith("…") for line in left)
    assert " ".join(text.strip() for text in right if text.startswith("  ")).startswith(LONG_PURPOSE)


def test_today_is_on_the_left_and_the_plan_on_the_right(project: Path, capsys) -> None:
    """The first row heads each tree, with today's files left and the planned modules right."""
    lines = _plan_text(capsys)
    header = next(line for line in lines if " | " in line)

    total = sum(len(text.splitlines()) for text in FILES.values())
    assert header.startswith(f"Today. {total} lines in 3 files")
    assert header.partition(" | ")[2].startswith("Planned.")


def test_json_output_holds_the_same_trees_under_layout(project: Path, capsys) -> None:
    """With --json, stdout is JSON alone and its layout field matches the printed trees."""
    assert run(["plan", "--json"]) is ExitCode.CLEAN
    report = json.loads(capsys.readouterr().out)
    left, right = _columns(_plan_text(capsys, "--force"))

    trees = report["layout"]
    assert [item["path"] for item in trees["before"]["files"]] == ["app.py", LONG_PATH, "pkg/tools.py"]
    assert trees["before"]["lines"] == sum(len(text.splitlines()) for text in FILES.values())
    printed_files = _counted(left)
    for item in trees["before"]["files"]:
        assert any(_shown(label, Path(item["path"]).name) and count == item["lines"] for label, count in printed_files)
    plan = tomllib.loads((project / "seams.plan.toml").read_text())
    assert [module["name"] for module in trees["after"]["modules"]] == [module["name"] for module in plan["module"]]
    assert [(module["name"], module["lines"]) for module in trees["after"]["modules"]] == _counted(right)
    assert [module["purpose"] for module in trees["after"]["modules"]] == [module["purpose"] for module in plan["module"]]
    assert {key for module in trees["after"]["modules"] for key in module} == {"name", "purpose", "lines"}
    assert trees["after"]["lines"] == sum(module["lines"] for module in trees["after"]["modules"])


def test_a_plan_with_no_modules_still_shows_both_trees(tmp_path: Path) -> None:
    """An empty repo gives empty trees rather than an error."""
    trees = layout(tmp_path, load_settings(tmp_path), {"module": []})
    lines = render(trees)

    assert trees == {"before": {"lines": 0, "files": []}, "after": {"lines": 0, "modules": []}}
    assert lines[0].startswith("Today. 0 lines in 0 files")
    assert all(len(line) <= WIDTH for line in lines)
