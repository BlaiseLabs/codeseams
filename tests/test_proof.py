"""Test the five proof checks seams apply runs before and after the moves, for Python code."""

from __future__ import annotations

import ast
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from own_source import source_files

import codeseams.applying.apply
import codeseams.cli
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.moves.move_python import Move
from codeseams.proving.proof import CHECKS, NO_OUTPUT_WARNING, ProofConfigError, proof_settings
from codeseams.proving.proof_commands import compare_output, first_difference, run_command
from codeseams.proving.proof_cycles import arrow, cycles, import_graph, new_cycles
from codeseams.proving.proof_imports import checked_names
from codeseams.proving.proof_trees import compare_trees, tree_snapshot
from codeseams.model_rules.settings import Settings

ROOT = Path(__file__).parents[1]
IDENTITY = {"GIT_AUTHOR_NAME": "Seams Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Seams Test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}
APP = {
    "app/__init__.py": '"""The app."""\n',
    "app/main.py": ('"""Main jobs."""\n\n\ndef first():\n    """Give one."""\n    return 1  # the start\n\n\n'
                    'def second():\n    return first() + 1\n'),
}
PLAN = ('version = 1\nseed = 0\n\n[[module]]\nname = "steps"\npurpose = "Gives the first step."\n'
        'members = ["app/main.py::first"]\n\n[[module]]\nname = "main"\npurpose = "Runs the jobs."\n'
        'members = ["app/main.py::second"]\n')
SHOW = 'python -c "from app.main import second; print(second())"'


@pytest.fixture(autouse=True)
def clean_git(monkeypatch):
    """Give git an identity, keep the user's git config out and put this Python first on PATH."""
    for name, value in IDENTITY.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}")


@pytest.fixture
def no_model_or_network(monkeypatch):
    """Fail the test if apply or its proof loads a model or opens a socket in this process."""
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("the proof must not call a model or the network")

    monkeypatch.setattr(codeseams.cli, "load_model", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def _git(root: Path, *arguments: str) -> str:
    """Run git in *root* and return its output."""
    return subprocess.run(["git", *arguments], cwd=root, capture_output=True, encoding="utf-8", check=True).stdout


def _proof_toml(test_command: str = "python -c pass", outputs: list[str] | None = None, extra: str = "") -> str:
    """Return a seams.toml with a [proof] table."""
    lines = ["[proof]", f"test_command = {json.dumps(test_command)}"]
    if outputs is not None:
        lines.append(f"output_commands = {json.dumps(outputs)}")
    return "\n".join([*lines, extra]).rstrip() + "\n"


def _repo(root: Path, proof: str | None, files: dict[str, str] | None = None, plan: str = PLAN) -> Path:
    """Make a git repository with the files and seams.toml in one commit and an uncommitted plan."""
    contents = {**(files or APP), **({"seams.toml": proof} if proof is not None else {})}
    for name, text in contents.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / ".gitattributes").write_text("* -text\n", encoding="utf-8")
    _git(root, "init", "--quiet", "--initial-branch=main")
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", "Start")
    (root / "seams.plan.toml").write_text(plan, encoding="utf-8")
    return root


def _apply(root: Path, monkeypatch, capsys, *extra: str) -> tuple[ExitCode, list[str], list[str]]:
    """Run seams apply in *root* and return the exit code, stdout lines and stderr lines."""
    monkeypatch.chdir(root)
    code = run(["apply", *extra])
    captured = capsys.readouterr()
    return code, captured.out.splitlines(), captured.err.splitlines()


def _start(root: Path) -> tuple[str, str, str]:
    """Return HEAD, the checked out branch and the status, to show the start branch is as it was."""
    return (_git(root, "rev-parse", "HEAD"), _git(root, "rev-parse", "--abbrev-ref", "HEAD"),
            _git(root, "status", "--porcelain", "--untracked-files=all"))


def _branches(root: Path, pattern: str) -> list[str]:
    """Return the local branches that match a pattern."""
    return [line.strip().lstrip("* ") for line in _git(root, "branch", "--list", pattern).splitlines()]


def _after_move(monkeypatch, change) -> None:
    """Run *change* on the scratch worktree after each real move, to seed a failure the mover did not make."""
    real_move = codeseams.applying.apply.move

    def changed(work: Path, files: list[str], plan_move: Move, *rest: object) -> list[str]:
        touched = real_move(work, files, plan_move, *rest)
        change(work, plan_move)
        return touched

    monkeypatch.setattr(codeseams.applying.apply, "move", changed)


def _edit(path: Path, old: str, new: str) -> None:
    """Replace text in a file, failing when the text is not there."""
    text = path.read_text(encoding="utf-8")
    assert old in text, (old, text)
    path.write_text(text.replace(old, new), encoding="utf-8")


def _saved(root: Path) -> dict[str, object]:
    """Return the saved proof JSON."""
    return json.loads((root / ".seams" / "proof.json").read_text(encoding="utf-8"))


def _status(saved: dict[str, object]) -> dict[str, str]:
    """Map each check name to its status in a saved proof."""
    return {item["check"]: item["status"] for item in saved["checks"]}


def _assert_rolled_back(root: Path, start: tuple[str, str, str], err: list[str], step: str) -> dict[str, object]:
    """Check the failed proof rolled back, named its step, kept the failed branch and saved the proof."""
    assert _start(root) == start
    failed = _branches(root, "seams/failed-*")
    assert len(failed) == 1 and not _branches(root, "seams/apply-*")
    assert err[-1].startswith(f"The proof failed at {step}.")
    assert f"kept on branch {failed[0]} for a look." in err[-1]
    saved = _saved(root)
    assert saved["passed"] is False and saved["rolled_back"] is True and saved["branch"] == failed[0]
    assert _status(saved)[step] == "fail"
    return saved


# Criterion 1. Tests exit 0 on the starting commit or apply refuses, and exit 0 again after the moves.

def test_tests_that_fail_on_the_starting_commit_refuse_the_start_and_branch_nothing(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """The proof does not start. Exit 1, the start is as it was and no branch of any kind is made."""
    root = _repo(tmp_path, _proof_toml('python -c "raise SystemExit(3)"'))
    start = _start(root)

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert err[0].startswith("The tests fail on the starting commit, so the proof cannot start.")
    assert "exited 3" in err[0] and err[0].endswith("Apply refused, nothing was branched or changed.")
    assert _start(root) == start
    assert not _branches(root, "seams/*")
    assert _git(root, "worktree", "list").count("\n") == 1
    assert not any(line.startswith("Made branch") for line in out)


def test_with_no_test_command_apply_refuses_in_one_line(tmp_path: Path, monkeypatch, capsys) -> None:
    """No [proof] test_command means nothing can be proven, so apply exits 2 and changes nothing."""
    root = _repo(tmp_path, None)
    start = _start(root)

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.TOOL_ERROR
    message = ("seams apply needs a test command to prove the move. Set test_command in [tool.seams.proof] in "
               "pyproject.toml, or in [proof] in seams.toml. Nothing was changed.")
    assert err == [message]
    assert _start(root) == start and not _branches(root, "seams/*")


def test_tests_that_pass_before_and_fail_after_the_moves_fail_the_proof(tmp_path: Path, monkeypatch, capsys) -> None:
    """A test command that passes only while app/steps.py is missing fails the tests check and rolls back."""
    command = 'python -c "import os, sys; sys.exit(os.path.exists(\'app/steps.py\'))"'
    root = _repo(tmp_path, _proof_toml(command))
    start = _start(root)

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    saved = _assert_rolled_back(root, start, err, "tests")
    assert any(line.split()[:2] == ["fail", "tests"] and "exited 0 before the moves and exited 1 after" in line
               for line in out)
    assert saved["checks"][0]["details"] == [command]


def test_a_test_command_that_runs_past_the_timeout_counts_as_a_failure(tmp_path: Path, monkeypatch, capsys) -> None:
    """The time limit is [proof] timeout in seconds. Running past it after the moves fails the tests check."""
    command = 'python -c "import os, time; os.path.exists(\'app/steps.py\') and time.sleep(30)"'
    root = _repo(tmp_path, _proof_toml(command, extra="timeout = 1"))
    start = _start(root)

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    _assert_rolled_back(root, start, err, "tests")
    assert any("ran past the 1 second limit and was stopped" in line for line in out)


def test_the_proof_settings_are_checked_before_anything_runs() -> None:
    """Bad values in [proof] are config errors. The defaults are a 600 second limit and this Python."""
    good = proof_settings(Settings({"proof": {"test_command": ["pytest", "-q"]}}))
    assert good.timeout == 600 and good.python == sys.executable and good.output_commands == ()
    for table in ({"test_command": ""}, {"test_command": "pytest", "output_commands": "x"},
                  {"test_command": "pytest", "timeout": 0}, {"test_command": 3}):
        with pytest.raises(ProofConfigError):
            proof_settings(Settings({"proof": table}))


# Criterion 2. Each moved definition has the same syntax tree before and after, by qualified name.

def _tree_move() -> list[Move]:
    """Return one move of first from app/main.py to app/steps.py."""
    return [Move("steps", "Gives the first step.", "app/steps.py", (("app/main.py", ("first",)),))]


def _write(root: Path, files: dict[str, str]) -> None:
    """Write files under *root*."""
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


@pytest.mark.parametrize(("after", "same"), [
    ('def first():\n    """Give one."""\n    return 1\n', True),
    ('# moved here\ndef first( ):\n\n    """Give one."""\n    return (1)   # still one\n', True),
    ('def first():\n    """Give one."""\n    return 2  # the start\n', False),
    ('def first():\n    """Give two."""\n    return 1  # the start\n', False),
    ('def first(x=None):\n    """Give one."""\n    return 1\n', False),
    ('def second():\n    """Give one."""\n    return 1\n', False),
])
def test_syntax_trees_ignore_comments_and_spacing_but_not_one_token(tmp_path: Path, after: str, same: bool) -> None:
    """ast.dump without positions. Comments, blank lines and spacing do not count. Tokens and docstrings do."""
    _write(tmp_path, {"app/main.py": APP["app/main.py"]})
    before = tree_snapshot(tmp_path, _tree_move())
    _write(tmp_path, {"app/steps.py": f'"""Steps."""\n\n\n{after}'})

    compared, problems = compare_trees(tmp_path, _tree_move(), before)

    assert compared == 1
    assert problems == ([] if same else [problems[0]])
    if not same:
        assert problems[0] in {"app/main.py::first and app/steps.py::first have different syntax trees",
                               "app/main.py::first has no match at app/steps.py::first after the move"}


_RESPELL_BEFORE = {
    "app/__init__.py": "",
    "app/core.py": "def check(v):\n    return v\n\n\ndef other(v):\n    return v\n",
    "app/main.py": ("from app import core\nfrom app.core import check as schema_check\n\n\n"
                    "def first(v):\n    return core.check(v) + schema_check(v)\n"),
}
_RESPELL_MOVE = [Move("steps", "Steps.", "app/steps.py", (("app/core.py", ("check",)), ("app/main.py", ("first",))))]


def test_a_local_import_the_mover_drops_beside_its_target_still_compares_equal(tmp_path: Path) -> None:
    """from .core import check inside a function, with check moved beside it, is the same check without it."""
    _write(tmp_path, {**_RESPELL_BEFORE, "app/main.py": "def first(v):\n    from .core import check\n    return check(v)\n"})
    before = tree_snapshot(tmp_path, _RESPELL_MOVE)
    _write(tmp_path, {"app/steps.py": "def check(v):\n    return v\n\n\ndef first(v):\n    return check(v)\n"})

    assert compare_trees(tmp_path, _RESPELL_MOVE, before)[1] == []


@pytest.mark.parametrize(("body", "same"), [
    ("return check(v) + check(v)", True),
    ("return steps.check(v) + check(v)", True),
    ("return core.other(v) + check(v)", False),
    ("return check(v) + other(v)", False),
    ("from app.core import other\n    return check(v) + other(v)", False),
])
def test_syntax_trees_compare_what_each_name_points_at(tmp_path: Path, body: str, same: bool) -> None:
    """core.check, an alias of check and check beside it are one definition. Pointing elsewhere is a change."""
    _write(tmp_path, _RESPELL_BEFORE)
    before = tree_snapshot(tmp_path, _RESPELL_MOVE)
    _write(tmp_path, {"app/steps.py": ("from app import core, steps\nfrom app.core import other\n\n\n"
                                       f"def check(v):\n    return v\n\n\ndef first(v):\n    {body}\n")})

    _, problems = compare_trees(tmp_path, _RESPELL_MOVE, before)

    assert problems == ([] if same else ["app/main.py::first and app/steps.py::first have different syntax trees"])


def test_a_one_token_change_to_a_moved_function_fails_the_syntax_tree_step(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """The tests still pass, so only the syntax tree check catches return 1 turning into return 2."""
    root = _repo(tmp_path, _proof_toml())
    start = _start(root)
    _after_move(monkeypatch, lambda work, plan_move: plan_move.count and _edit(
        work / "app/steps.py", "return 1", "return 2"))

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    saved = _assert_rolled_back(root, start, err, "syntax trees")
    assert _status(saved) == {"tests": "pass", "syntax trees": "fail", "old imports": "pass", "cycles": "pass",
                              "output commands": "skipped"}
    assert saved["checks"][1]["details"] == ["app/main.py::first and app/steps.py::first have different syntax trees"]
    assert any("1 of 1 moved definitions changed" in line for line in out)


# Criterion 3. Every name importable from its old path resolves to the same object from old and new paths.

def test_the_names_checked_are_moved_public_and_all_but_not_private_or_imported(tmp_path: Path) -> None:
    """The rule. Moved names, public module-level definitions and __all__, never _private names or imports."""
    _write(tmp_path, {"pkg/old.py": ('import os\nfrom json import dumps\n\n__all__ = ["dumps", "Thing"]\n'
                                     'LIMIT = 3\n_hidden = 1\n\n\nclass Thing:\n    pass\n\n\n'
                                     'def _helper():\n    pass\n\n\ndef job():\n    return LIMIT\n')})
    moves = [Move("work", "Does work.", "pkg/work.py", (("pkg/old.py", ("job", "_helper")),))]

    names = checked_names(tmp_path, moves)

    assert names == [("pkg/old.py", "LIMIT", ""), ("pkg/old.py", "Thing", ""), ("pkg/old.py", "_helper", "pkg/work.py"),
                     ("pkg/old.py", "dumps", ""), ("pkg/old.py", "job", "pkg/work.py")]


def test_an_old_import_that_no_longer_resolves_fails_the_old_imports_step(tmp_path: Path, monkeypatch, capsys) -> None:
    """Dropping the import and the forwarding entry from app/main.py breaks from app.main import first."""
    root = _repo(tmp_path, _proof_toml())
    start = _start(root)

    def drop(work: Path, plan_move: Move) -> None:
        if plan_move.count:
            _edit(work / "app/main.py", '    "first": "app.steps",\n', "")
            _edit(work / "app/main.py", "from app.steps import first\n", "")

    _after_move(monkeypatch, drop)

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    saved = _assert_rolled_back(root, start, err, "old imports")
    assert saved["checks"][2]["details"] == [
        "app.main.first raised AttributeError: module 'app.main' has no attribute 'first'"]
    assert _status(saved)["syntax trees"] == "pass"


def test_a_copy_left_at_the_old_path_is_a_different_object_and_fails(tmp_path: Path, monkeypatch, capsys) -> None:
    """A second definition at the old path imports fine but is not the moved object, so the step fails."""
    root = _repo(tmp_path, _proof_toml())
    start = _start(root)
    copy = '\n\ndef first():\n    """Give one."""\n    return 1\n'
    _after_move(monkeypatch, lambda work, plan_move: plan_move.count and (work / "app/main.py").write_text(
        (work / "app/main.py").read_text(encoding="utf-8") + copy, encoding="utf-8"))

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    saved = _assert_rolled_back(root, start, err, "old imports")
    assert saved["checks"][2]["details"] == ["app.main.first and app.steps.first are different objects"]


def test_names_that_would_not_import_before_the_move_are_left_out_with_the_reason(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """Only a name importable before the move can be compared. One that raised, here on purpose, is said and skipped."""
    files = {**APP, "app/main.py": "raise RuntimeError('no config')\n" + APP["app/main.py"]}
    root = _repo(tmp_path, _proof_toml(), files)

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, err
    line = next(line for line in out if "old imports" in line)
    assert line.split()[0] == "skipped"
    assert "would not import before the move. importing app.main raised RuntimeError: no config." in line


def test_names_behind_a_package_that_is_not_installed_are_skipped_and_said(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """A missing package outside the project is named as not installed, with the setting that fixes it."""
    files = {**APP, "app/main.py": "import not_a_real_package_xyz\n" + APP["app/main.py"]}
    root = _repo(tmp_path, _proof_toml(), files)

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, err
    line = next(line for line in out if "old imports" in line)
    assert line.split()[0] == "skipped"
    assert "not_a_real_package_xyz is not installed. If that is a missing package, set python" in line


def test_names_still_compared_when_others_would_not_import(tmp_path: Path, monkeypatch, capsys) -> None:
    """A module meant for another system is left out, while the names that do import are still compared."""
    files = {**APP, "app/win.py": "import ctypes\nKERNEL = ctypes.not_on_this_system(1)\n"}
    plan = PLAN + '\n[[module]]\nname = "kernel"\npurpose = "Opens the kernel."\nmembers = ["app/win.py::KERNEL"]\n'
    root = _repo(tmp_path, _proof_toml(), files, plan)

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, err
    line = next(line for line in out if "old imports" in line)
    assert line.split()[0] == "pass"
    assert "1 name could not be checked because it would not import before the move." in line


# Criterion 4. Cycles after the move are a subset of those before. A new cycle is named by its files.

def test_import_graph_follows_load_time_imports_only(tmp_path: Path) -> None:
    """Relative, absolute and from-package imports count. Imports in functions and under TYPE_CHECKING do not."""
    _write(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/a.py": "from . import b\nfrom pkg.c import thing\n",
        "pkg/b.py": "import pkg.c\n\n\ndef late():\n    from pkg import a\n",
        "pkg/c.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from pkg import a\nthing = 1\n",
    })
    files = ["pkg/__init__.py", "pkg/a.py", "pkg/b.py", "pkg/c.py"]

    graph = import_graph(tmp_path, files)

    assert graph == {"pkg/__init__.py": [], "pkg/a.py": ["pkg/b.py", "pkg/c.py"], "pkg/b.py": ["pkg/c.py"],
                     "pkg/c.py": []}
    assert cycles(graph) == []


def test_a_new_cycle_is_named_by_its_files_and_an_old_one_is_allowed() -> None:
    """A cycle inside one that was there before passes. A cycle with a new file or edge is named as a loop."""
    before = cycles({"a.py": ["b.py"], "b.py": ["a.py"], "c.py": []})
    same = {"a.py": ["b.py"], "b.py": ["a.py"], "c.py": [], "d.py": []}
    grown = {"a.py": ["b.py"], "b.py": ["a.py"], "c.py": ["d.py"], "d.py": ["c.py"]}

    assert before == [frozenset({"a.py", "b.py"})]
    assert new_cycles(before, same) == []
    assert new_cycles(before, grown) == [["c.py", "d.py"]]
    assert arrow(["c.py", "d.py"]) == "c.py -> d.py -> c.py"


def test_a_file_joining_an_old_cycle_is_named_in_the_new_loop() -> None:
    """When c joins the old loop a <-> b, the named loop holds c, not just the old a -> b -> a."""
    before = cycles({"a.py": ["b.py"], "b.py": ["a.py"], "c.py": []})
    joined = {"a.py": ["b.py", "c.py"], "b.py": ["a.py"], "c.py": ["a.py"]}

    assert new_cycles(before, joined) == [["a.py", "c.py"]]


def test_two_old_cycles_linked_into_one_name_the_new_link() -> None:
    """Two old loops joined by new imports b -> c and d -> a are named by a loop through a new import."""
    before = cycles({"a.py": ["b.py"], "b.py": ["a.py"], "c.py": ["d.py"], "d.py": ["c.py"]})
    merged = {"a.py": ["b.py"], "b.py": ["a.py", "c.py"], "c.py": ["d.py"], "d.py": ["a.py", "c.py"]}

    loop = new_cycles(before, merged)

    assert loop == [["a.py", "b.py", "c.py", "d.py"]]
    assert not any(set(loop[0]) <= old for old in before)


def test_a_new_import_cycle_after_the_move_fails_the_cycles_step(tmp_path: Path, monkeypatch, capsys) -> None:
    """app/steps.py importing app.main at load time makes a new loop, which fails the step and names both files."""
    root = _repo(tmp_path, _proof_toml())
    start = _start(root)
    _after_move(monkeypatch, lambda work, plan_move: plan_move.count and _edit(
        work / "app/steps.py", '"""Gives the first step."""\n', '"""Gives the first step."""\n\nimport app.main\n'))

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    saved = _assert_rolled_back(root, start, err, "cycles")
    assert saved["checks"][3]["details"] == [["app/main.py", "app/steps.py"]]
    assert any("app/main.py -> app/steps.py -> app/main.py" in line for line in out)


# Criterion 5. Output commands match stdout and exit code byte for byte. None set means skipped and a warning.

def test_matching_output_commands_pass(tmp_path: Path, monkeypatch, capsys) -> None:
    """The same stdout and exit code before and after pass. Stderr is not compared."""
    noisy = 'python -c "import sys, time; print(time.time(), file=sys.stderr); print(42)"'
    root = _repo(tmp_path, _proof_toml(outputs=[SHOW, noisy]))

    code, out, _ = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, out
    assert _status(_saved(root))["output commands"] == "pass"
    assert NO_OUTPUT_WARNING not in out


def test_changed_stdout_fails_and_names_the_first_differing_byte(tmp_path: Path, monkeypatch, capsys) -> None:
    """second() printing 3 instead of 2 after the move fails the step with the byte offset as evidence."""
    root = _repo(tmp_path, _proof_toml(outputs=[SHOW]))
    start = _start(root)
    _after_move(monkeypatch, lambda work, plan_move: plan_move.module == "main" and _edit(
        work / "app/main.py", "return first() + 1", "return first() + 2"))

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    saved = _assert_rolled_back(root, start, err, "output commands")
    assert saved["checks"][4]["details"] == [f"{SHOW} gave stdout differs at byte 0, b'2\\n' before and b'3\\n' after"]


def test_a_changed_exit_code_fails_the_output_step(tmp_path: Path, monkeypatch, capsys) -> None:
    """Same stdout, different exit code, is a failure."""
    command = 'python -c "import os, sys; print(1); sys.exit(os.path.exists(\'app/steps.py\'))"'
    root = _repo(tmp_path, _proof_toml(outputs=[command]))
    start = _start(root)

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    saved = _assert_rolled_back(root, start, err, "output commands")
    assert saved["checks"][4]["details"] == [f"{command} gave exit code 0 before and 1 after"]


def test_with_no_output_commands_the_step_is_skipped_and_apply_goes_ahead_with_a_warning(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """Skipped, never a silent pass, with exactly one warning line, and apply still exits 0."""
    root = _repo(tmp_path, _proof_toml())

    code, out, _ = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    assert out.count(NO_OUTPUT_WARNING) == 1
    assert _status(_saved(root))["output commands"] == "skipped"
    assert _git(root, "rev-parse", "--abbrev-ref", "HEAD").startswith("seams/apply-")


def test_output_comparison_is_byte_for_byte(tmp_path: Path) -> None:
    """A trailing space is a difference. The first differing byte is reported, also when one output is longer."""
    assert first_difference(b"abc", b"abc") is None
    assert first_difference(b"abc", b"abd") == 2
    assert first_difference(b"abc", b"abc ") == 3
    before = run_command([sys.executable, "-c", "print('a')"], tmp_path, 10)
    after = run_command([sys.executable, "-c", "print('a ')"], tmp_path, 10)
    assert compare_output(before, before) == ""
    assert "stdout differs at byte 1" in compare_output(before, after)


# Criterion 6. One line per check with status and evidence, saved as JSON. Any fail rolls back. No model call.

def test_the_proof_prints_one_line_per_check_and_saves_the_json(
    tmp_path: Path, monkeypatch, capsys, no_model_or_network,
) -> None:
    """Five lines in a fixed order, each with pass, fail or skipped and evidence, and the same in .seams/proof.json."""
    root = _repo(tmp_path, _proof_toml(outputs=[SHOW]))

    code, out, _ = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    start = out.index("Proof, with no model call.")
    rows = out[start + 1:start + 6]
    assert [row.split(None, 1)[1].startswith(check) for row, check in zip(rows, CHECKS)] == [True] * 5
    assert all(row.split()[0] == "pass" for row in rows)
    saved = _saved(root)
    assert [item["check"] for item in saved["checks"]] == list(CHECKS)
    assert all(set(item) == {"check", "status", "evidence", "details"} and item["evidence"]
               for item in saved["checks"])
    assert saved["passed"] is True and saved["model_calls"] == 0 and saved["rolled_back"] is False
    assert "The proof is saved in .seams/proof.json." in out
    assert _git(root, "status", "--porcelain") == "?? seams.plan.toml\n"


def test_the_json_report_holds_the_proof(tmp_path: Path, monkeypatch, capsys, no_model_or_network) -> None:
    """seams apply --json carries the proof, and the warning goes to stderr so stdout stays JSON."""
    root = _repo(tmp_path, _proof_toml())

    code, out, err = _apply(root, monkeypatch, capsys, "--json")

    assert code is ExitCode.CLEAN
    report = json.loads("\n".join(out))
    assert [item["check"] for item in report["proof"]["checks"]] == list(CHECKS)
    assert report["proof"]["model_calls"] == 0
    assert err[-1] == NO_OUTPUT_WARNING


def test_a_plan_that_moves_nothing_shows_skipped_with_zero_compared(tmp_path: Path, monkeypatch, capsys) -> None:
    """With nothing to compare the definition and import checks say skipped, never a silent pass."""
    plan = ('version = 1\nseed = 0\n\n[[module]]\nname = "main"\npurpose = "Runs the jobs."\n'
            'members = ["app/main.py::first", "app/main.py::second"]\n')
    root = _repo(tmp_path, _proof_toml(), plan=plan)

    code, _, _ = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    checks = {item["check"]: item for item in _saved(root)["checks"]}
    assert checks["syntax trees"]["status"] == "skipped" and checks["syntax trees"]["evidence"].startswith("0 ")
    assert checks["old imports"]["status"] == "skipped" and checks["old imports"]["evidence"].startswith("0 ")


def test_the_proof_modules_import_no_model_code() -> None:
    """The proof is plain scripts. None of its modules imports the model package or a vendor SDK."""
    for path in source_files("proof*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        imported |= {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        assert not any(name.startswith(("codeseams.models", "codeseams.scoring.score", "openai", "anthropic", "ollama"))
                       for name in imported), path


def test_the_move_fixture_passes_every_check(tmp_path: Path, monkeypatch, capsys, no_model_or_network) -> None:
    """The py_move fixture, with its own tests and an output command, passes all five checks."""
    fixture = ROOT / "tests" / "fixtures" / "py_move"
    files = {path.relative_to(fixture / "before").as_posix(): path.read_text(encoding="utf-8")
             for path in (fixture / "before").rglob("*") if path.is_file() and "__pycache__" not in path.parts}
    root = _repo(tmp_path, None, files, (fixture / "seams.plan.toml").read_text(encoding="utf-8"))

    code, out, _ = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, out
    assert _status(_saved(root)) == dict.fromkeys(CHECKS, "pass")
    assert any("5 moved definitions compared" in line for line in out)


def test_a_proof_that_crashes_after_the_moves_rolls_back(tmp_path: Path, monkeypatch, capsys) -> None:
    """A crash in a check counts as a failure, so the start branch is put back and the work is kept aside."""
    root = _repo(tmp_path, _proof_toml())
    start = _start(root)

    def crash(*_: object) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(codeseams.applying.apply, "verify", crash)
    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert err[-1].startswith("The apply crashed. RuntimeError: disk full")
    assert _start(root) == start and len(_branches(root, "seams/failed-*")) == 1
