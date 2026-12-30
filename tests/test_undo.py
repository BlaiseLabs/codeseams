"""Test that seams undo reverts only the commits of the most recent seams apply, or changes nothing."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from codeseams.cli import run
from codeseams.exits import ExitCode

IDENTITY = {"GIT_AUTHOR_NAME": "Seams Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Seams Test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}
APP = {
    "app/__init__.py": '"""The app."""\n',
    "app/main.py": ('"""Main jobs."""\n\n\ndef first():\n    """Give one."""\n    return 1\n\n\n'
                    'def third():\n    """Give three."""\n    return 3\n\n\n'
                    'def second():\n    """Add the others."""\n    return first() + third()\n'),
    "notes.txt": "Notes.\n",
}
# Three modules, so apply makes three commits. Module main stays in app/main.py, so its commit is empty.
PLAN = ('version = 1\nseed = 0\n\n'
        '[[module]]\nname = "steps"\npurpose = "Gives the first step."\nmembers = ["app/main.py::first"]\n\n'
        '[[module]]\nname = "totals"\npurpose = "Gives the third step."\nmembers = ["app/main.py::third"]\n\n'
        '[[module]]\nname = "main"\npurpose = "Runs the jobs."\nmembers = ["app/main.py::second"]\n')
PROOF = '[proof]\ntest_command = "python -c pass"\n'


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


def _write(root: Path, files: dict[str, str]) -> None:
    """Write text files under *root*."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _commit(root: Path, files: dict[str, str], message: str) -> str:
    """Write files, commit everything and return the new HEAD."""
    _write(root, files)
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", message)
    return _git(root, "rev-parse", "HEAD").strip()


def _repo(root: Path) -> Path:
    """Make a repository with the app, seams.toml and the plan all committed, so git status starts empty."""
    root.mkdir(parents=True, exist_ok=True)
    (root / ".gitattributes").write_text("* -text\n", encoding="utf-8")
    _git(root, "init", "--quiet", "--initial-branch=main")
    _commit(root, {**APP, "seams.toml": PROOF, "seams.plan.toml": PLAN}, "Start")
    return root


def _seams(root: Path, monkeypatch, capsys, *arguments: str) -> tuple[ExitCode, list[str], list[str]]:
    """Run a seams command in *root* and return the exit code, stdout lines and stderr lines."""
    monkeypatch.chdir(root)
    code = run(list(arguments))
    captured = capsys.readouterr()
    return code, captured.out.splitlines(), captured.err.splitlines()


def _applied(tmp_path: Path, monkeypatch, capsys) -> tuple[Path, str, str]:
    """Make the repository and apply the plan. Return the root, the starting commit and the apply branch."""
    root = _repo(tmp_path / "repo")
    start = _git(root, "rev-parse", "HEAD").strip()
    code, out, err = _seams(root, monkeypatch, capsys, "apply")
    assert code is ExitCode.CLEAN, (out, err)
    return root, start, _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()


def _apply_commits(root: Path, start: str) -> list[str]:
    """Return the commits apply made after *start*, newest first."""
    return _git(root, "rev-list", "--grep=^Seams-Apply: ", f"{start}..HEAD").split()


def _state(root: Path) -> tuple[str, str, str, str, str]:
    """Return HEAD, the branch, the branch list, the exact status and the index tree, to show nothing changed."""
    return (_git(root, "rev-parse", "HEAD"), _git(root, "rev-parse", "--abbrev-ref", "HEAD"),
            _git(root, "branch", "--list"), _git(root, "status", "--porcelain", "--untracked-files=all"),
            _git(root, "write-tree"))


def _file_at(root: Path, revision: str, path: str) -> str:
    """Return a file's text in a commit."""
    return _git(root, "show", f"{revision}:{path}")


def _one_sentence(lines: list[str]) -> None:
    """Assert the output is one line holding one plain sentence."""
    assert len(lines) == 1, lines
    assert lines[0].endswith(".") and ". " not in lines[0] and ":" not in lines[0], lines[0]


def _no_scratch_left(root: Path) -> None:
    """Assert undo left no scratch worktree or temp folder behind."""
    assert len(_git(root, "worktree", "list").splitlines()) == 1
    assert not list(Path(tempfile.gettempdir()).glob("seams-undo-*"))


# Criterion 1. Apply then undo with nothing on top leaves no diff from the start and a clean tree.

def test_apply_then_undo_leaves_no_diff_from_the_start_and_a_clean_tree(tmp_path, monkeypatch, capsys) -> None:
    root, start, branch = _applied(tmp_path, monkeypatch, capsys)
    assert branch.startswith("seams/apply-")
    branches = _git(root, "branch", "--list")

    code, out, err = _seams(root, monkeypatch, capsys, "undo")

    assert code is ExitCode.CLEAN, (out, err)
    assert _git(root, "diff", start, "HEAD") == ""
    assert _git(root, "status", "--porcelain", "--untracked-files=all") == ""
    assert _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip() == branch
    assert _git(root, "branch", "--list") == branches
    _no_scratch_left(root)


# Criterion 2. N module commits and one unrelated commit. All N are reverted and the unrelated change stays.

def test_undo_reverts_all_n_module_commits_and_keeps_an_unrelated_commit(tmp_path, monkeypatch, capsys) -> None:
    root, start, _ = _applied(tmp_path, monkeypatch, capsys)
    module_commits = _apply_commits(root, start)
    assert len(module_commits) == 3
    unrelated = _commit(root, {"notes.txt": "Notes.\nA later note.\n"}, "Add a note")

    code, out, err = _seams(root, monkeypatch, capsys, "undo")

    assert code is ExitCode.CLEAN, (out, err)
    assert _git(root, "diff", "--name-only", start, "HEAD").split() == ["notes.txt"]
    for path in ("app/__init__.py", "app/main.py"):
        assert _file_at(root, "HEAD", path) == APP[path]
    assert not (root / "app" / "steps.py").exists() and not (root / "app" / "totals.py").exists()
    assert (root / "notes.txt").read_text(encoding="utf-8") == "Notes.\nA later note.\n"
    _git(root, "merge-base", "--is-ancestor", unrelated, "HEAD")  # Fails the test when it is not an ancestor.
    reverts = _git(root, "rev-list", f"{unrelated}..HEAD").split()
    assert len(reverts) == 3
    assert _git(root, "status", "--porcelain", "--untracked-files=all") == ""


def test_undo_commits_as_seams_when_git_has_no_identity(tmp_path, monkeypatch, capsys) -> None:
    """With no author identity set, undo still commits its reverts and says who it committed as."""
    root, _, _ = _applied(tmp_path, monkeypatch, capsys)
    for name in IDENTITY:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    code, out, err = _seams(root, monkeypatch, capsys, "undo")

    assert code is ExitCode.CLEAN, (out, err)
    assert "Git had no author identity. Seams committed as seams <seams@localhost>." in out
    assert _git(root, "log", "-1", "--format=%an <%ae>").strip() == "seams <seams@localhost>"


# Criterion 3. Apply marks its commits with a Seams-Apply trailer. Undo reverts only the most recent apply's.

def test_apply_commits_carry_a_trailer_with_one_id_for_the_run(tmp_path, monkeypatch, capsys) -> None:
    root, start, branch = _applied(tmp_path, monkeypatch, capsys)

    trailers = _git(root, "log", "--format=%(trailers:key=Seams-Apply,valueonly)", f"{start}..HEAD").split()

    assert trailers == [branch, branch, branch]


def test_undo_reverts_only_commits_with_the_trailer_of_the_most_recent_apply(tmp_path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path / "repo")
    _commit(root, {"old.txt": "From an older apply.\n"}, "Older apply\n\nSeams-Apply: seams/apply-20260101-000000")
    _commit(root, {"hand.txt": "By hand.\n"}, "A hand commit")
    start = _git(root, "rev-parse", "HEAD").strip()
    code, out, err = _seams(root, monkeypatch, capsys, "apply")
    assert code is ExitCode.CLEAN, (out, err)
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()

    code, out, err = _seams(root, monkeypatch, capsys, "undo")

    assert code is ExitCode.CLEAN, (out, err)
    assert _git(root, "diff", start, "HEAD") == ""
    assert (root / "old.txt").exists() and (root / "hand.txt").exists()
    undone = _git(root, "log", "--format=%(trailers:key=Seams-Undo,valueonly)", f"{start}..HEAD").split()
    assert undone == [branch, branch, branch]


# Criterion 4. No apply to undo, or the last one already undone, exits 1 with one plain sentence and no change.

def test_with_no_apply_undo_exits_1_with_one_sentence_and_changes_nothing(tmp_path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path / "repo")
    before = _state(root)

    code, out, err = _seams(root, monkeypatch, capsys, "undo")

    assert code is ExitCode.PROBLEMS_FOUND
    assert out == []
    _one_sentence(err)
    assert "no seams apply" in err[0]
    assert _state(root) == before


def test_a_second_undo_exits_1_with_one_sentence_and_changes_nothing(tmp_path, monkeypatch, capsys) -> None:
    root, _, branch = _applied(tmp_path, monkeypatch, capsys)
    assert _seams(root, monkeypatch, capsys, "undo")[0] is ExitCode.CLEAN
    before = _state(root)

    code, out, err = _seams(root, monkeypatch, capsys, "undo")

    assert code is ExitCode.PROBLEMS_FOUND
    assert out == []
    _one_sentence(err)
    assert "already undone" in err[0] and branch in err[0]
    assert _state(root) == before
    _no_scratch_left(root)


def test_on_a_branch_without_the_apply_commits_there_is_no_apply_to_undo(tmp_path, monkeypatch, capsys) -> None:
    root, _, _ = _applied(tmp_path, monkeypatch, capsys)
    _git(root, "switch", "--quiet", "main")
    before = _state(root)

    code, _, err = _seams(root, monkeypatch, capsys, "undo")

    assert code is ExitCode.PROBLEMS_FOUND
    _one_sentence(err)
    assert _state(root) == before


def test_a_rolled_back_apply_is_not_an_apply_to_undo(tmp_path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path / "repo")
    _commit(root, {"seams.toml": '[proof]\ntest_command = "python -c \\"import os, sys; '
                                 'sys.exit(os.path.exists(\'app/steps.py\'))\\""\n'}, "Fail after the moves")
    code, _, err = _seams(root, monkeypatch, capsys, "apply")
    assert code is ExitCode.PROBLEMS_FOUND and "seams/failed-" in "\n".join(err)
    before = _state(root)

    code, _, err = _seams(root, monkeypatch, capsys, "undo")

    assert code is ExitCode.PROBLEMS_FOUND
    _one_sentence(err)
    assert _state(root) == before


# Criterion 5. Uncommitted changes, or a later commit that conflicts, stop undo with nothing changed.

def test_uncommitted_changes_stop_undo_and_name_the_files(tmp_path, monkeypatch, capsys) -> None:
    root, _, _ = _applied(tmp_path, monkeypatch, capsys)
    (root / "app" / "main.py").write_text("# edited\n", encoding="utf-8")
    (root / "scratch.txt").write_text("new\n", encoding="utf-8")
    before = _state(root)
    status = subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, check=True).stdout

    code, out, err = _seams(root, monkeypatch, capsys, "undo")

    assert code is ExitCode.PROBLEMS_FOUND
    assert out == []
    assert "app/main.py" in err[0] and "scratch.txt" in err[0]
    assert _state(root) == before
    assert subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, check=True).stdout == status
    assert (root / "app" / "main.py").read_text(encoding="utf-8") == "# edited\n"


def test_a_conflicting_later_commit_stops_undo_and_names_the_files(tmp_path, monkeypatch, capsys) -> None:
    root, _, _ = _applied(tmp_path, monkeypatch, capsys)
    _commit(root, {"app/main.py": '"""Main jobs, rewritten."""\n\n\ndef second():\n    return 4\n'}, "Rewrite main")
    before = _state(root)
    files = {path: path.read_bytes() for path in (root / "app").glob("*.py")}

    code, out, err = _seams(root, monkeypatch, capsys, "undo")

    assert code is ExitCode.PROBLEMS_FOUND
    assert out == []
    assert len(err) == 1 and "conflicts" in err[0] and "app/main.py" in err[0]
    assert _state(root) == before
    assert {path: path.read_bytes() for path in (root / "app").glob("*.py")} == files
    assert not Path(root, _git(root, "rev-parse", "--git-path", "REVERT_HEAD").strip()).exists()
    _no_scratch_left(root)


# Criterion 6. The output lists the hashes of the reverted commits and the new HEAD.

def test_the_output_lists_the_reverted_hashes_and_the_new_head(tmp_path, monkeypatch, capsys) -> None:
    root, start, branch = _applied(tmp_path, monkeypatch, capsys)
    module_commits = _apply_commits(root, start)

    code, out, _ = _seams(root, monkeypatch, capsys, "undo")

    assert code is ExitCode.CLEAN
    head = _git(root, "rev-parse", "HEAD").strip()
    reverted = [line for line in out if line.startswith("Reverted ")]
    assert [line.split()[1] for line in reverted] == [commit[:7] for commit in module_commits]
    assert f"HEAD is now {head[:7]} on branch {branch}. Every other commit is still in place." in out


def test_json_output_lists_full_hashes_newest_first_and_the_new_head(tmp_path, monkeypatch, capsys) -> None:
    root, start, branch = _applied(tmp_path, monkeypatch, capsys)
    module_commits = _apply_commits(root, start)

    code, out, _ = _seams(root, monkeypatch, capsys, "undo", "--json")

    assert code is ExitCode.CLEAN
    report = json.loads("\n".join(out))
    assert report["apply"] == branch
    assert [item["commit"] for item in report["reverted"]] == module_commits
    made = _git(root, "rev-list", "--reverse", f"{module_commits[0]}..HEAD").split()
    assert [item["revert"] for item in report["reverted"]] == made
    assert report["head"] == _git(root, "rev-parse", "HEAD").strip()
    assert report["usage"]["calls"] == 0
