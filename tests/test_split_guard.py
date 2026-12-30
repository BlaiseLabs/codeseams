"""Tests for split verification against an unchanged Git test suite."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from codeseams.split.class_check import class_check
from codeseams.split.test_guard import changed_tests


def _commit(repo: Path, message: str) -> None:
    """Commit fixture files with a local identity."""
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.email=test@example.invalid", "-c", "user.name=Split Test", "commit", "-qm", message],
        cwd=repo,
        check=True,
    )


def test_changed_tests_names_changed_added_and_removed_python_and_ts(tmp_path: Path) -> None:
    """The guard recognizes Python and dot-test TypeScript files in every change state."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "test_old.py").write_text("assert True\n")
    (tmp_path / "gone.test.ts").write_text("it('x', () => {})\n")
    _commit(tmp_path, "base")
    (tmp_path / "test_old.py").write_text("assert False\n")
    (tmp_path / "gone.test.ts").unlink()
    (tmp_path / "added.test.ts").write_text("it('new', () => {})\n")
    changes = changed_tests(tmp_path, "HEAD")
    assert {(change["file"], change["kind"]) for change in changes} == {
        ("added.test.ts", "added"),
        ("gone.test.ts", "removed"),
        ("test_old.py", "changed"),
    }


def test_class_check_fails_when_a_method_is_changed_by_hand(tmp_path: Path) -> None:
    """The Git worktree comparison catches a source edit after the baseline commit."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    core = package / "core.py"
    core.write_text("class Thing:\n    def value(self):\n        return 1\n")
    _commit(tmp_path, "base")
    core.write_text("class Thing:\n    def value(self):\n        return 2\n")
    report = class_check(tmp_path, "HEAD", "pkg", sys.executable, [])
    assert any("Thing.value changed" in problem for problem in report["problems"])
