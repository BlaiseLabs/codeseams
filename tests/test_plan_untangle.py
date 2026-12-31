"""Test that seams plan never writes a plan its own check or seams apply would refuse."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import tomllib

import codeseams.cli
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.model_rules.settings import load_settings
from codeseams.planning.plan import _groups, build_plan, definitions_in, write_plan
from codeseams.planning.plan_check import Module, check_plan
from codeseams.planning.plan_cycles import TINY_LINES, PlanError, untangle
from codeseams.planning.vague_names import DEFAULT_VAGUE_NAMES, suggest_name

FIXTURE = Path(__file__).parent / "fixtures" / "py_tangle"
IDENTITY = {"GIT_AUTHOR_NAME": "Seams Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Seams Test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}


@pytest.fixture
def no_model_or_network(monkeypatch):
    """Fail the test if a model is loaded or a socket is opened."""
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("this run must not call a model or the network")

    monkeypatch.setattr(codeseams.cli, "load_model", refuse)
    monkeypatch.setattr(codeseams.cli, "find_local_model", lambda: None)  # No Ollama or LM Studio runs here.
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture
def git_identity(monkeypatch):
    """Give git an identity, keep the user's git config out, and let the proof find this Python."""
    for name, value in IDENTITY.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}")


def _git(root: Path, *arguments: str) -> str:
    """Run git in *root* and return its output."""
    return subprocess.run(["git", *arguments], cwd=root, capture_output=True, encoding="utf-8", check=True).stdout


def _tangle_repo(root: Path) -> Path:
    """Copy the tangled fixture into a git repository with one commit."""
    shutil.copytree(FIXTURE / "before", root)
    (root / ".gitattributes").write_text("* -text\n", encoding="utf-8")
    _git(root, "init", "--quiet", "--initial-branch=main")
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", "Start")
    return root


def _modules(plan: dict) -> list[Module]:
    """Turn a fresh plan into the modules the check reads."""
    return [Module(item["name"], item["purpose"], tuple(item["members"])) for item in plan["module"]]


def _name_them(path: Path) -> None:
    """Do what a developer does after a run with no model. Name each module and give it a purpose, nothing else."""
    plan = tomllib.loads(path.read_text(encoding="utf-8"))
    for number, module in enumerate(plan["module"], 1):
        module["name"], module["purpose"] = f"rules_part_{number}", f"Holds part {number} of the trait rules."
    write_plan(path, plan)


# The fixture is shaped like the CultureScript run. One big file whose groups call each other both ways.

def test_the_fixture_groups_alone_would_add_import_cycles() -> None:
    """Graph communities on their own split core.py into groups that import each other, as the real run did."""
    root = FIXTURE / "before"
    settings = load_settings(root)
    definitions = definitions_in(root, settings)
    groups = _groups(definitions, settings.get("max_module_lines"))
    modules = [Module(f"group_{index}", "A group.", tuple(item.identifier for item in group))
               for index, group in enumerate(groups)]

    problems = check_plan(root, settings, modules).code_problems()

    assert any(problem.startswith("New import cycle") for problem in problems)


def test_the_built_plan_passes_the_check_and_keeps_the_line_limit() -> None:
    """After grouping, every new cycle is gone, no module passes max_module_lines and every definition is placed."""
    root = FIXTURE / "before"
    settings = load_settings(root)
    definitions = {item.identifier: item for item in definitions_in(root, settings)}

    plan, _ = build_plan(root, settings, None)
    result = check_plan(root, settings, _modules(plan))

    assert result.code_problems() == []
    members = [member for module in plan["module"] for member in module["members"]]
    assert sorted(members) == sorted(definitions)
    assert all(sum(definitions[m].lines for m in module["members"]) <= 60 for module in plan["module"])


def test_plan_then_apply_succeeds_with_no_model(tmp_path: Path, monkeypatch, capsys, no_model_or_network,
                                                git_identity) -> None:
    """seams plan, naming the modules, then seams apply moves the code and every proof check passes."""
    root = _tangle_repo(tmp_path / "tangle")
    monkeypatch.chdir(root)

    assert run(["plan"]) is ExitCode.CLEAN
    capsys.readouterr()
    assert run(["plan", "--check"]) is ExitCode.PROBLEMS_FOUND
    unnamed = capsys.readouterr().out
    assert "New import cycle" not in unnamed and "placeholder name" in unnamed
    _name_them(root / "seams.plan.toml")

    code = run(["apply"])
    out = capsys.readouterr().out

    assert code is ExitCode.CLEAN, out
    assert out.splitlines()[0].startswith("The plan is valid.")
    assert "Model calls: 0. Tokens: 0. Cost: 0." in out
    assert _git(root, "rev-parse", "--abbrev-ref", "HEAD").startswith("seams/apply-")
    tests = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"], cwd=root,
                           capture_output=True, encoding="utf-8", check=False)
    assert tests.returncode == 0, tests.stdout


def test_no_plan_module_is_under_10_lines_when_a_related_module_can_take_it() -> None:
    """The 1-line constants and the version line are folded into a neighbour instead of a module of their own."""
    root = FIXTURE / "before"
    settings = load_settings(root)
    lines = {item.identifier: item.lines for item in definitions_in(root, settings)}

    plan, _ = build_plan(root, settings, None)

    assert all(sum(lines[member] for member in module["members"]) >= TINY_LINES for module in plan["module"])


# The untangle step on small hand-made graphs.

def _definitions(tmp_path: Path, files: dict[str, str]) -> list:
    """Write the files and return their definitions."""
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    return definitions_in(tmp_path, load_settings(tmp_path))


def _function(name: str, calls: list[str], size: int) -> str:
    """Return a function of *size* lines that calls each named function."""
    body = [f"    {call}()" for call in calls] + [f"    step_{index} = {index}" for index in range(size - 2 - len(calls))]
    return "\n".join([f"def {name}():", *body, "    return 0", ""]) + "\n"


def _cycle_count(definitions: list, groups: list[list]) -> int:
    """Count the new import cycles between groups."""
    from codeseams.planning.plan_cycles import _Graph

    return len(_Graph(definitions).new_cycles(groups))


def test_a_cycle_that_fits_is_merged_into_one_module(tmp_path: Path) -> None:
    """Two groups that call each other and fit the limit together become one module."""
    definitions = _definitions(tmp_path, {"app.py": _function("a", ["b"], 12) + _function("b", ["a"], 12)})
    groups = [[definitions[0]], [definitions[1]]]
    assert _cycle_count(definitions, groups) == 1

    result = untangle(groups, definitions, 100)

    assert [[item.name for item in group] for group in result] == [["a", "b"]]


def test_a_cycle_too_big_to_merge_moves_the_fewest_definitions_back(tmp_path: Path) -> None:
    """When merging would pass the limit, the one helper that closes the cycle goes to the module calling it."""
    source = (_function("parse", ["parse_word", "emit_quote"], 20) + _function("parse_word", [], 20)
              + _function("emit", ["emit_quote", "parse_word"], 20) + _function("emit_quote", [], 10)
              + _function("emit_all", ["emit"], 12))
    definitions = _definitions(tmp_path, {"core.py": source})
    by_name = {item.name: item for item in definitions}
    groups = [[by_name["parse"], by_name["parse_word"]], [by_name["emit"], by_name["emit_quote"], by_name["emit_all"]]]
    assert _cycle_count(definitions, groups) == 1

    result = untangle(groups, definitions, 55)

    assert _cycle_count(definitions, result) == 0
    assert sorted(sorted(item.name for item in group) for group in result) == [
        ["emit", "emit_all"], ["emit_quote", "parse", "parse_word"]]
    assert all(sum(item.lines for item in group) <= 55 for group in result)


def test_when_no_move_fits_the_groups_are_laid_out_in_dependency_order(tmp_path: Path) -> None:
    """Neither a merge nor a move fits 40 lines, so the definitions are cut in dependency order with no cycle."""
    source = (_function("a1", ["b1"], 20) + _function("a2", [], 20)
              + _function("b1", [], 20) + _function("b2", ["a2"], 20))
    definitions = _definitions(tmp_path, {"core.py": source})
    by_name = {item.name: item for item in definitions}
    groups = [[by_name["a1"], by_name["a2"]], [by_name["b1"], by_name["b2"]]]
    assert _cycle_count(definitions, groups) == 1

    result = untangle(groups, definitions, 40)

    assert _cycle_count(definitions, result) == 0
    assert all(sum(item.lines for item in group) <= 40 for group in result)
    assert sorted(item.name for group in result for item in group) == ["a1", "a2", "b1", "b2"]


def test_a_loop_of_definitions_larger_than_the_limit_is_a_plan_error(tmp_path: Path) -> None:
    """Definitions that call each other in a loop cannot be split without a cycle, so the plan says why."""
    definitions = _definitions(tmp_path, {"app.py": _function("a", ["b"], 30) + _function("b", ["a"], 30)})

    with pytest.raises(PlanError, match="use each other in a loop"):
        untangle([[definitions[0]], [definitions[1]]], definitions, 40)


def test_a_cycle_between_todays_files_may_stay_and_is_reported_as_existing(tmp_path: Path, monkeypatch,
                                                                          capsys) -> None:
    """Two files that already import each other keep their cycle. seams plan writes the plan and warns."""
    big = "".join(f"    step_{index} = {index}\n" for index in range(40))
    (tmp_path / "pyproject.toml").write_text("[tool.seams]\nmax_module_lines = 50\n", encoding="utf-8")
    (tmp_path / "left.py").write_text(f"import right\n\ndef go():\n{big}    return right.back()\n", encoding="utf-8")
    (tmp_path / "right.py").write_text(f"import left\n\ndef back():\n{big}    return left.go\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert run(["plan"]) is ExitCode.CLEAN

    captured = capsys.readouterr()
    assert "is already in the code, so it does not fail the check" in captured.err
    assert (tmp_path / "seams.plan.toml").is_file()


def test_plan_never_writes_a_plan_that_fails_its_own_check(tmp_path: Path, monkeypatch, capsys) -> None:
    """If grouping ever made a cycle, seams plan would say so, exit 2 and write nothing."""
    definitions = _definitions(tmp_path, {"app.py": _function("a", ["b"], 12) + _function("b", ["a"], 12)})
    cyclic = {"version": 1, "seed": 0, "module": [
        {"name": "first", "purpose": "First.", "members": [definitions[0].identifier]},
        {"name": "second", "purpose": "Second.", "members": [definitions[1].identifier]}]}
    monkeypatch.setattr(codeseams.cli, "build_plan", lambda *_: (cyclic, "Stub."))
    monkeypatch.chdir(tmp_path)

    assert run(["plan"]) is ExitCode.TOOL_ERROR

    err = capsys.readouterr().err
    assert "New import cycle first -> second -> first." in err
    assert "fails its own check, so it was not written" in err
    assert not (tmp_path / "seams.plan.toml").exists()


# Vague names get a suggestion from the purpose's main nouns, or one model call.

def test_suggestions_come_from_the_main_nouns_and_skip_the_leading_verb() -> None:
    """The two purposes from the CultureScript run give noun names, not the verb and its first object."""
    first = "Supplies dealbreaker parsing, rule merging, plugin loading, and the trait catalogue."
    second = "Provides type predicates and text utilities, plus the emitters."

    assert suggest_name(first, DEFAULT_VAGUE_NAMES) == "dealbreaker_parsing"
    assert suggest_name(second, DEFAULT_VAGUE_NAMES) == "type_predicates"
    assert suggest_name("Reads files and writes them.", DEFAULT_VAGUE_NAMES) == "files"
    assert suggest_name("Orchestrates the build.", DEFAULT_VAGUE_NAMES) == "build"


class _NamingModel:
    """Give a vague label, then answer the one vague-name question with *answer*. Count each kind of call."""

    name = "stub"

    def __init__(self, answer: str) -> None:
        self.answer, self.calls = answer, {"label": 0, "vague": 0, "other": 0}

    def complete(self, messages: list, **_: object) -> str:
        prompt = messages[0]["content"]
        if prompt.startswith("Name and describe"):
            self.calls["label"] += 1
            return '{"modules": [{"name": "helpers", "purpose": "Provides type predicates and text utilities."}]}'
        if prompt.startswith("These module names are vague"):
            self.calls["vague"] += 1
            return self.answer
        self.calls["other"] += 1
        return _prediction_answer(prompt)


def _plan_with(tmp_path: Path, monkeypatch, capsys, model: _NamingModel) -> str:
    """Run seams plan with a stub plan model and return stdout."""
    (tmp_path / "app.py").write_text(_function("only", [], 12), encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[tool.seams.model]\nprovider = "command"\nargv = ["stub"]\n', encoding="utf-8")
    monkeypatch.setattr(codeseams.cli, "load_model", lambda _: model)
    monkeypatch.chdir(tmp_path)
    assert run(["plan"]) is ExitCode.CLEAN
    return capsys.readouterr().out


def test_the_model_is_asked_once_for_a_clear_name(tmp_path: Path, monkeypatch, capsys) -> None:
    """With a model set, one call asks for the new name, and the refusal suggests it."""
    model = _NamingModel('{"names": {"helpers": "type_checks"}}')

    out = _plan_with(tmp_path, monkeypatch, capsys, model)

    assert model.calls["vague"] == 1
    assert "Module helpers is refused because its name is vague." in out
    assert "Try the name type_checks, or set allow_vague = true" in out
    plan = tomllib.loads((tmp_path / "seams.plan.toml").read_text(encoding="utf-8"))
    assert plan["module"][0]["name"] == "helpers"


def test_a_vague_or_failed_model_answer_falls_back_to_the_purpose(tmp_path: Path, monkeypatch, capsys) -> None:
    """A model answer that is itself vague is not suggested. The purpose's nouns are, after the one call."""
    model = _NamingModel('{"names": {"helpers": "string_utils"}}')

    out = _plan_with(tmp_path, monkeypatch, capsys, model)

    assert model.calls["vague"] == 1
    assert "Try the name type_predicates, or set allow_vague = true" in out


def _prediction_answer(prompt: str) -> str:
    """Answer the question-writing and guessing prompts of the plan's prediction with valid JSON."""
    if prompt.startswith("Write "):
        return '{"questions": [{"question": "Where does the number one come from?", "definition": "only"}]}'
    return '{"files": [1]}'
