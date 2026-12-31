"""Run seams undo: revert the commits of the most recent seams apply on the current branch, or change nothing."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from codeseams.applying.apply import (
    FALLBACK_NOTE,
    TRAILER,
    ApplyRefused,
    _no_interrupt,
    git,
    identity_arguments,
    uncommitted,
)
from codeseams.exits import ExitCode
from codeseams.model_rules.usage import Usage

UNDO_TRAILER = "Seams-Undo"
FIELD, RECORD, VALUES = "\x1f", "\x1e", "\x1d"
NO_HOOKS = f"core.hooksPath={os.devnull}"


class UndoStopped(Exception):
    """Undo did not change anything. The code says whether it was a problem (1) or a broken tool (2)."""

    def __init__(self, message: str, code: int = 1, files: list[str] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.files = files or []


@dataclass
class Entry:
    """One commit reachable from HEAD, with the apply and undo run ids its trailers carry."""

    commit: str
    title: str
    applies: list[str]
    undoes: list[str]


@dataclass
class UndoReport:
    """What an undo did, for the terminal and for JSON."""

    run: str
    branch: str
    head: str = ""
    reverted: list[dict[str, str]] = field(default_factory=list)
    fallback_identity: bool = False

    def as_json(self) -> dict[str, object]:
        """Return the report as plain data with full hashes."""
        return {"apply": self.run, "branch": self.branch, "reverted": self.reverted, "head": self.head,
                "usage": Usage().as_json()}


def history(root: Path) -> list[Entry]:
    """Return every commit reachable from HEAD, newest first, with its Seams-Apply and Seams-Undo values."""
    keys = (f"%(trailers:key={name},valueonly,separator=%x1d)" for name in (TRAILER, UNDO_TRAILER))
    text = git(root, "log", "--topo-order", f"--format=%H{FIELD}%s{FIELD}{FIELD.join(keys)}{RECORD}", "HEAD")
    entries = []
    for record in text.split(RECORD):
        parts = record.strip("\n").split(FIELD)
        if len(parts) == 4:
            entries.append(Entry(parts[0], parts[1], _values(parts[2]), _values(parts[3])))
    return entries


def _values(text: str) -> list[str]:
    """Split trailer values that git joined with the group separator."""
    return [value.strip() for value in text.split(VALUES) if value.strip()]


def target(entries: list[Entry]) -> tuple[str, list[Entry]]:
    """Return the run id of the most recent apply and its commits, newest first, or stop with one sentence.

    The most recent apply is the run id on the newest Seams-Apply commit. It counts as undone when any commit
    reachable from HEAD carries Seams-Undo with that run id. A rolled back apply left no commits here, so it never
    counts.
    """
    run = next((entry.applies[0] for entry in entries if entry.applies), "")
    if not run:
        raise UndoStopped("There is no seams apply on this branch to undo, so nothing was changed.")
    if any(run in entry.undoes for entry in entries):
        raise UndoStopped(f"The last apply, {run}, is already undone, so nothing was changed.")
    return run, [entry for entry in entries if run in entry.applies]


def undo(root: Path, plan_name: str = "seams.plan.toml") -> UndoReport:
    """Revert the most recent apply's commits in a scratch worktree, then fast-forward the checkout to the result.

    The developer's checkout is only touched once every revert has worked, so a refusal or a conflict leaves HEAD,
    the index and the files exactly as they were.
    """
    try:
        head = git(root, "rev-parse", "--verify", "HEAD").strip()
    except ApplyRefused as error:
        raise UndoStopped("seams undo needs a git repository with at least one commit.", 2) from error
    run, commits = target(history(root))
    dirty = uncommitted(root, root / plan_name)
    if dirty:
        raise UndoStopped(f"The working tree has uncommitted changes in {_and(dirty)}. Commit or stash them, then "
                          "run seams undo again. Nothing was changed.", 1, dirty)
    report = UndoReport(run, git(root, "rev-parse", "--abbrev-ref", "HEAD").strip())
    report.fallback_identity = bool(identity_arguments(root))
    report.reverted = _revert_all(root, head, run, commits)
    report.head = git(root, "rev-parse", "HEAD").strip()
    return report


def _revert_all(root: Path, head: str, run: str, commits: list[Entry]) -> list[dict[str, str]]:
    """Make one revert commit per apply commit, newest first, in a scratch worktree, then fast-forward to them."""
    scratch = Path(tempfile.mkdtemp(prefix="seams-undo-"))
    tree = scratch / "tree"
    try:
        git(root, "worktree", "add", "--quiet", "--detach", str(tree), head)
        reverted = [_revert_one(tree, run, entry) for entry in commits]
        tip = git(tree, "rev-parse", "HEAD").strip()
        with _no_interrupt():
            git(root, "-c", NO_HOOKS, "merge", "--quiet", "--ff-only", tip)
    finally:
        with _no_interrupt():
            _remove_worktree(root, scratch, tree)
    return reverted


def _revert_one(tree: Path, run: str, entry: Entry) -> dict[str, str]:
    """Revert one commit and commit it with the Seams-Undo trailer, or stop and name the conflicting files."""
    done = subprocess.run(["git", "revert", "--no-commit", entry.commit], cwd=tree, capture_output=True,
                          encoding="utf-8", check=False)
    if done.returncode != 0:
        files = [path for path in git(tree, "diff", "--name-only", "--diff-filter=U").splitlines() if path]
        if not files:
            raise UndoStopped(f"git revert failed on {entry.commit[:7]}. {done.stderr.strip()} Nothing was changed.",
                              2)
        raise UndoStopped(f"Undo stopped because reverting {entry.commit[:7]} conflicts with later changes in "
                          f"{_and(files)}. Nothing was changed.", 1, files)
    message = f'Revert "{entry.title}"\n\nThis reverts commit {entry.commit}.\n\n{UNDO_TRAILER}: {run}\n'
    git(tree, *identity_arguments(tree), "-c", NO_HOOKS, "commit", "--quiet", "--no-verify", "--allow-empty",
        "-m", message)
    return {"commit": entry.commit, "title": entry.title, "revert": git(tree, "rev-parse", "HEAD").strip()}


def _remove_worktree(root: Path, scratch: Path, tree: Path) -> None:
    """Remove the scratch worktree, its folder and any revert state it held."""
    if tree.exists():
        subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=root, capture_output=True,
                       check=False)
    shutil.rmtree(scratch, ignore_errors=True)
    subprocess.run(["git", "worktree", "prune"], cwd=root, capture_output=True, check=False)


def _and(names: list[str]) -> str:
    """Join names as a, b and c."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def run_undo(root: Path, as_json: bool, output: TextIO) -> ExitCode:
    """Undo the last apply. Refusals go to *output* as plain sentences, the report to stdout."""
    try:
        report = undo(root)
    except (UndoStopped, ApplyRefused) as error:
        print(f"{error}", file=output)
        return ExitCode(error.code)
    except KeyboardInterrupt:
        print("The undo was interrupted before it finished. Nothing was changed.", file=output)
        return ExitCode.PROBLEMS_FOUND
    if as_json:
        print(json.dumps(report.as_json(), indent=2))
    else:
        print_undo(report)
    return ExitCode.CLEAN


def print_undo(report: UndoReport) -> None:
    """List each reverted commit and its revert by short hash, then the new HEAD."""
    count = len(report.reverted)
    print(f"Undid the apply {report.run} with {count} revert commit{'s' if count != 1 else ''}.")
    if report.fallback_identity:
        print(FALLBACK_NOTE)
    for item in report.reverted:
        print(f"Reverted {item['commit'][:7]} ({item['title']}) with {item['revert'][:7]}.")
    where = "detached HEAD" if report.branch == "HEAD" else f"branch {report.branch}"
    print(f"HEAD is now {report.head[:7]} on {where}. Every other commit is still in place.")
    print(Usage().line())
