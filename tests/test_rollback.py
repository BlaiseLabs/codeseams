"""Test that a failed, crashed, timed out or interrupted seams apply puts everything back and keeps the work aside."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import pytest

import codeseams.applying.apply
import codeseams.proving.proof
from codeseams.applying.apply import ApplyFailed, ApplyRefused, apply_moves, plan_moves
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.moves.move_python import Move
from codeseams.planning.plan_check import read_plan
from codeseams.proving.proof import CHECKS, ProofSettings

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
AFTER_MOVES = "os.path.exists('app/steps.py')"
FAILED = re.compile(r"seams/failed-\d{8}-\d{6}(-\d+)?")


@pytest.fixture(autouse=True)
def clean_git(monkeypatch):
    """Give git an identity, keep the user's git config out and put this Python first on PATH."""
    for name, value in IDENTITY.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}")


def _git(root: Path, *arguments: str) -> str:
    """Run git in *root* and return its output."""
    return subprocess.run(["git", *arguments], cwd=root, capture_output=True, encoding="utf-8", check=True).stdout


def _proof_toml(test_command: str | list[str] = "python -c pass", outputs: list[str] | None = None,
                timeout: float | None = None) -> str:
    """Return a seams.toml with a [proof] table."""
    lines = ["[proof]", f"test_command = {json.dumps(test_command)}"]
    if outputs is not None:
        lines.append(f"output_commands = {json.dumps(outputs)}")
    if timeout is not None:
        lines.append(f"timeout = {timeout}")
    return "\n".join(lines) + "\n"


def _repo(root: Path, proof: str) -> Path:
    """Make a git repository with the app, seams.toml and the plan in one commit, so git status starts empty."""
    for name, text in {**APP, "seams.toml": proof, "seams.plan.toml": PLAN}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / ".gitattributes").write_text("* -text\n", encoding="utf-8")
    _git(root, "init", "--quiet", "--initial-branch=main")
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", "Start")
    return root


def _apply(root: Path, monkeypatch, capsys) -> tuple[ExitCode, list[str], list[str]]:
    """Run seams apply in *root* and return the exit code, stdout lines and stderr lines."""
    monkeypatch.chdir(root)
    code = run(["apply"])
    captured = capsys.readouterr()
    return code, captured.out.splitlines(), captured.err.splitlines()


def _scratch() -> set[str]:
    """Return the scratch folders apply makes in the temp folder."""
    return {path.name for path in Path(tempfile.gettempdir()).glob("seams-apply-*")}


def _snapshot(root: Path) -> dict[str, object]:
    """Return what a rollback must put back. HEAD, the checked out branch, the status and the scratch folders."""
    return {"head": _git(root, "rev-parse", "HEAD").strip(), "branch": _git(root, "rev-parse", "--abbrev-ref", "HEAD"),
            "status": _git(root, "status", "--porcelain"), "scratch": _scratch(),
            "worktrees": _git(root, "worktree", "list").count("\n")}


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


def _assert_put_back(root: Path, before: dict[str, object], err: list[str]) -> str:
    """Check criterion 1 in full and return the kept branch.

    The start branch is checked out at the start commit, git status is empty, no scratch worktree or temp folder
    remains, the apply branch is kept as seams/failed-<date-time> and the report names it.
    """
    assert _snapshot(root) == before
    assert _git(root, "status", "--porcelain") == ""
    failed = _branches(root, "seams/failed-*")
    assert len(failed) == 1 and FAILED.fullmatch(failed[0]), failed
    assert not _branches(root, "seams/apply-*")
    assert f"kept on branch {failed[0]} for a look." in err[-1]
    return failed[0]


# Criteria 1 and 2. A seeded failure in each of the five steps rolls back, names the step and exits 1.

def _seed_tests(root: Path, monkeypatch) -> None:
    """Tests that pass only while app/steps.py is missing."""
    _rewrite_proof(root, _proof_toml(f'python -c "import os, sys; sys.exit({AFTER_MOVES})"'))


def _seed_trees(root: Path, monkeypatch) -> None:
    """A one-token change to the moved function. The tests still pass."""
    _after_move(monkeypatch, lambda work, plan_move: plan_move.count and _edit(
        work / "app/steps.py", "return 1", "return 2"))


def _seed_imports(root: Path, monkeypatch) -> None:
    """A copy left at the old path, so the old and new paths give different objects."""
    copy = '\n\ndef first():\n    """Give one."""\n    return 1\n'
    _after_move(monkeypatch, lambda work, plan_move: plan_move.count and (work / "app/main.py").write_text(
        (work / "app/main.py").read_text(encoding="utf-8") + copy, encoding="utf-8"))


def _seed_cycles(root: Path, monkeypatch) -> None:
    """The new file imports app.main at load time, which makes a new loop."""
    _after_move(monkeypatch, lambda work, plan_move: plan_move.count and _edit(
        work / "app/steps.py", '"""Gives the first step."""\n', '"""Gives the first step."""\n\nimport app.main\n'))


def _seed_outputs(root: Path, monkeypatch) -> None:
    """second() prints 3 instead of 2 after the moves."""
    _rewrite_proof(root, _proof_toml(outputs=[SHOW]))
    _after_move(monkeypatch, lambda work, plan_move: plan_move.module == "main" and _edit(
        work / "app/main.py", "return first() + 1", "return first() + 2"))


def _rewrite_proof(root: Path, proof: str) -> None:
    """Commit a new seams.toml, so the start commit holds it."""
    (root / "seams.toml").write_text(proof, encoding="utf-8")
    _git(root, "commit", "--quiet", "-am", "Proof settings")


SEEDS = {"tests": _seed_tests, "syntax trees": _seed_trees, "old imports": _seed_imports, "cycles": _seed_cycles,
         "output commands": _seed_outputs}


@pytest.mark.parametrize("step", CHECKS)
def test_a_seeded_failure_in_each_step_rolls_back_and_names_that_step(
    step: str, tmp_path: Path, monkeypatch, capsys,
) -> None:
    """Each of the five steps fails alone. The report names it, exits 1 and the start is put back exactly."""
    root = _repo(tmp_path, _proof_toml())
    SEEDS[step](root, monkeypatch)
    before = _snapshot(root)

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert err[-1].startswith(f"The proof failed at {step}. Nothing was changed on your branch.")
    failed = _assert_put_back(root, before, err)
    saved = _saved(root)
    assert saved["failed_steps"] == [step] and saved["rolled_back"] is True and saved["branch"] == failed
    assert any(line.split()[0] == "fail" and step in line for line in out)
    assert len(_git(root, "rev-list", f"main..{failed}").split()) == 2


# Criterion 3. A crash or a time-out in a step is a failure of that step. Ctrl-C rolls back too.

CHECK_FUNCTIONS = {"tests": "_tests_check", "syntax trees": "_trees_check", "old imports": "_imports_check",
                   "cycles": "_cycles_check", "output commands": "_outputs_check"}


@pytest.mark.parametrize("step", CHECKS)
def test_a_step_that_crashes_fails_that_step_and_rolls_back(step: str, tmp_path: Path, monkeypatch, capsys) -> None:
    """The crash is the evidence of the step that was running. The other steps still run."""
    root = _repo(tmp_path, _proof_toml())
    before = _snapshot(root)

    def crash(*_: object) -> None:
        raise RuntimeError("seeded crash")

    monkeypatch.setattr(codeseams.proving.proof, CHECK_FUNCTIONS[step], crash)
    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert err[-1].startswith(f"The proof failed at {step}.")
    _assert_put_back(root, before, err)
    checks = {item["check"]: item for item in _saved(root)["checks"]}
    assert checks[step]["evidence"] == f"The {step} check crashed. RuntimeError: seeded crash."
    assert [name for name, item in checks.items() if item["status"] == "fail"] == [step]


@pytest.mark.parametrize("step", ["old imports", "output commands"])
def test_a_step_that_runs_past_the_timeout_fails_and_rolls_back(step: str, tmp_path: Path, monkeypatch,
                                                                capsys) -> None:
    """[proof] timeout limits every command the proof runs. Here the import probe or an output command hangs."""
    hang = f'python -c "import os, time; {AFTER_MOVES} and time.sleep(30)"'
    root = _repo(tmp_path, _proof_toml(outputs=[hang] if step == "output commands" else None, timeout=3))
    if step == "old imports":
        _after_move(monkeypatch, lambda work, plan_move: plan_move.count and (work / "app/main.py").write_text(
            (work / "app/main.py").read_text(encoding="utf-8") + "\nimport time\ntime.sleep(30)\n",
            encoding="utf-8"))
    before = _snapshot(root)

    started = time.monotonic()
    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND and time.monotonic() - started < 25
    assert err[-1].startswith(f"The proof failed at {step}.")
    _assert_put_back(root, before, err)
    assert any("ran past the 3 second limit and was stopped" in line for line in out)


@pytest.mark.skipif(os.name == "nt", reason="sends a POSIX SIGINT. Windows delivers Ctrl-C as KeyboardInterrupt too.")
def test_ctrl_c_during_the_proof_rolls_back(tmp_path: Path) -> None:
    """A real SIGINT to seams apply while the tests run after the moves. The test command is stopped too."""
    marker = tmp_path / "tests-started"
    hang = ("import os, pathlib, time\n"
            f"if {AFTER_MOVES}:\n    pathlib.Path({str(marker)!r}).touch()\n    time.sleep(60)\n")
    root = _repo(tmp_path / "repo", _proof_toml(["python", "-c", hang]))
    before = _snapshot(root)
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    process = subprocess.Popen([sys.executable, "-m", "codeseams", "apply"], cwd=root, env=environment,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + 60
    while not marker.exists() and time.monotonic() < deadline and process.poll() is None:
        time.sleep(0.1)
    assert marker.exists(), process.communicate()

    process.send_signal(signal.SIGINT)
    out, err = process.communicate(timeout=60)

    assert process.returncode == ExitCode.PROBLEMS_FOUND, (out, err)
    lines = err.splitlines()
    assert lines[-1].startswith("The apply was interrupted during the tests step of the proof.")
    _assert_put_back(root, before, lines)


def test_ctrl_c_while_moving_rolls_back(tmp_path: Path, monkeypatch, capsys) -> None:
    """Ctrl-C during the second move keeps the first module's commit on the failed branch."""
    root = _repo(tmp_path, _proof_toml())
    before = _snapshot(root)

    def interrupt(work: Path, plan_move: Move) -> None:
        if plan_move.module == "main":
            raise KeyboardInterrupt

    _after_move(monkeypatch, interrupt)
    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert err[-1].startswith("The apply was interrupted while moving code.")
    failed = _assert_put_back(root, before, err)
    assert len(_git(root, "rev-list", f"main..{failed}").split()) == 1


def test_ctrl_c_before_the_branch_is_made_keeps_no_branch(tmp_path: Path, monkeypatch, capsys) -> None:
    """With no branch yet there is nothing to keep, and the report says so."""
    root = _repo(tmp_path, _proof_toml())
    before = _snapshot(root)

    def interrupt(_: Path) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(codeseams.applying.apply, "_clean", interrupt)
    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert err[-1] == "The apply was interrupted while moving code. Nothing was changed and no branch was kept."
    assert _snapshot(root) == before and not _branches(root, "seams/*")


@pytest.mark.skipif(os.name == "nt", reason="raises SIGINT with os.kill, which is POSIX only.")
def test_a_second_ctrl_c_during_the_rollback_cannot_stop_it(tmp_path: Path, monkeypatch, capsys) -> None:
    """A SIGINT that arrives while the scratch worktree is being removed is ignored, so the rollback finishes."""
    root = _repo(tmp_path, _proof_toml())
    _seed_trees(root, monkeypatch)
    before = _snapshot(root)
    real_remove, signals = codeseams.applying.apply._remove_worktree, []

    def remove(*arguments: Path) -> None:
        signals.append(1)
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(0.05)
        real_remove(*arguments)

    monkeypatch.setattr(codeseams.applying.apply, "_remove_worktree", remove)
    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND and signals
    assert err[-1].startswith("The proof failed at syntax trees.")
    _assert_put_back(root, before, err)
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler


# Criterion 1 in the corners. A rollback that cannot finish, a detached start and two failures in one second.

def test_a_rollback_that_cannot_finish_exits_2_and_says_how_to_finish_it(tmp_path: Path, monkeypatch,
                                                                         capsys) -> None:
    """The checkout is untouched. The report gives the start commit and the commands that finish the rollback."""
    root = _repo(tmp_path, _proof_toml())
    _seed_trees(root, monkeypatch)
    head = _git(root, "rev-parse", "HEAD").strip()

    def locked(*_: object) -> None:
        raise ApplyRefused("git branch failed. Unable to lock the ref.", 2)

    monkeypatch.setattr(codeseams.applying.apply, "_rename_branch", locked)
    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.TOOL_ERROR
    assert err[-1].startswith("The proof failed at syntax trees. The rollback did not finish (git branch failed. "
                              "Unable to lock the ref.). Your checkout was not changed.")
    assert f"It started on main at commit {head}." in err[-1]
    assert "To finish by hand run git switch main, then git worktree remove --force " in err[-1]
    assert re.search(r"git branch -m seams/apply-\d{8}-\d{6} seams/failed-\d{8}-\d{6}", err[-1])
    assert _git(root, "rev-parse", "HEAD").strip() == head and _git(root, "status", "--porcelain") == ""
    assert _saved(root)["rolled_back"] is False


def test_a_failed_apply_from_a_detached_head_puts_the_detached_head_back(tmp_path: Path, monkeypatch,
                                                                         capsys) -> None:
    """With no starting branch, the starting commit is checked out detached again."""
    root = _repo(tmp_path, _proof_toml())
    _git(root, "switch", "--quiet", "--detach")
    _seed_cycles(root, monkeypatch)
    before = _snapshot(root)
    assert before["branch"] == "HEAD\n"

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND and err[-1].startswith("The proof failed at cycles.")
    _assert_put_back(root, before, err)


def test_two_failures_in_the_same_second_keep_two_branches(tmp_path: Path, monkeypatch) -> None:
    """The second failed branch gets -2, so no failed work is ever overwritten."""
    root = _repo(tmp_path, _proof_toml())
    _seed_trees(root, monkeypatch)
    moves = plan_moves(read_plan(root / "seams.plan.toml"))
    now = datetime(2026, 12, 17, 10, 15, 0)

    names = []
    for _ in range(2):
        with pytest.raises(ApplyFailed) as caught:
            apply_moves(root, moves, ProofSettings("python -c pass"), now)
        names.append(caught.value.failed_branch)

    assert names == ["seams/failed-20261217-101500", "seams/failed-20261217-101500-2"]
    assert sorted(_branches(root, "seams/*")) == names
