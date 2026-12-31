"""Run seams apply: refuse an unsafe start, then move code on a new branch with one commit per plan module."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from codeseams.model_rules.usage import Usage
from codeseams.moves.move_files import MoveError
from codeseams.moves.move_js import js_suffix, move_js
from codeseams.moves.move_python import Move, move
from codeseams.planning.plan_check import Module
from codeseams.proving.proof import (
    Baseline,
    ProofInterrupted,
    ProofNotStarted,
    ProofResult,
    ProofSettings,
    Step,
    baseline,
    verify,
)
from codeseams.source_files import JS_SUFFIXES, is_js

TRAILER = "Seams-Apply"


class ApplyRefused(Exception):
    """Apply did not start and changed nothing. The code says whether it was a problem (1) or a broken tool (2)."""

    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.code = code


class ApplyFailed(Exception):
    """Apply stopped part way and was rolled back. The partial work is kept on a branch for a look."""

    def __init__(self, message: str, failed_branch: str, proof: ProofResult | None = None, code: int = 1) -> None:
        super().__init__(message)
        self.failed_branch = failed_branch
        self.proof = proof
        self.code = code


class ProofFailed(Exception):
    """A proof check failed after the moves, which starts the rollback."""

    def __init__(self, result: ProofResult) -> None:
        super().__init__(", ".join(result.failed()))
        self.result = result


@dataclass
class ApplyReport:
    """What an apply did, for the terminal and for JSON."""

    branch: str
    start_branch: str
    start_commit: str
    modules: list[dict[str, object]] = field(default_factory=list)
    proof: ProofResult | None = None
    package: dict[str, object] | None = None
    fallback_identity: bool = False
    before: Baseline | None = field(default=None, repr=False)

    def as_json(self) -> dict[str, object]:
        """Return the report as plain data, with the proof and the model use of the run."""
        result = {"branch": self.branch, "start": {"branch": self.start_branch, "commit": self.start_commit},
                  "modules": self.modules, "proof": self.proof.as_json() if self.proof else None,
                  "usage": Usage().as_json()}
        if self.package is not None:
            result["package"] = self.package
        return result


Change = Callable[[Path, str, ApplyReport], None]


def plan_moves(modules: list[Module]) -> list[Move]:
    """Turn plan modules into moves. Names such as __all__ and __version__ stay in their own file."""
    homes: dict[tuple[str, str], str] = {}
    return [plan_move(module, homes) for module in modules]


def plan_move(module: Module, homes: dict[tuple[str, str], str]) -> Move:
    """Turn one plan module into its move, recording in *homes* which module takes each name of each file."""
    _one_language(module)
    target = module_file(module)
    sources: dict[str, list[str]] = {}
    for member in module.members:
        path, _, name = member.partition("::")
        name = name.partition("@")[0]
        _claim(homes, (path, name), module.name)
        if path != target and not _stays(name) and name not in sources.setdefault(path, []):
            sources[path].append(name)
    moving = tuple(sorted((path, tuple(names)) for path, names in sources.items() if names))
    return Move(module.name, module.purpose, target, moving)


def module_file(module: Module) -> str:
    """Return the file a module lives in. It is its name next to the file of its first member.

    A module named after a package whose first member is in that package's __init__.py stays in that file, and the
    same goes for a JS or TS folder's index file. A JS or TS module takes the suffix js_suffix picks.
    """
    paths = [member.partition("::")[0] for member in module.members]
    first = paths[0] if paths else ""
    folder = first.rpartition("/")[0]
    stem = first.rpartition("/")[2].partition(".")[0]
    package = first.endswith("__init__.py") or (is_js(first) and stem == "index")
    if package and folder.rpartition("/")[2] == module.name:
        return first
    suffix = js_suffix(paths) if is_js(first) else ".py"
    return f"{folder}/{module.name}{suffix}" if folder else f"{module.name}{suffix}"


def _one_language(module: Module) -> None:
    """Stop when a module mixes Python and JS or TS definitions, which one file cannot hold."""
    kinds = {is_js(member.partition("::")[0]) for member in module.members}
    if len(kinds) > 1:
        raise MoveError(f"Module {module.name} mixes Python with JavaScript or TypeScript definitions, and one file "
                        "cannot hold both. Put them in separate modules.")


def _stays(name: str) -> bool:
    """Say whether a name describes its own file, as __all__ and __version__ do, so it never moves."""
    return name.startswith("__") and name.endswith("__")


def _claim(homes: dict[tuple[str, str], str], key: tuple[str, str], module: str) -> None:
    """Stop when two definitions with one name in one file go to different modules."""
    if homes.setdefault(key, module) != module:
        raise MoveError(f"{key[0]} defines {key[1]} more than once, and the plan puts them in modules "
                        f"{homes[key]} and {module}. Put them in one module.")


def git(cwd: Path, *arguments: str) -> str:
    """Run git and return its output, raising ApplyRefused with git's own words when it fails."""
    completed = subprocess.run(["git", *arguments], cwd=cwd, capture_output=True, encoding="utf-8", check=False)
    if completed.returncode != 0:
        raise ApplyRefused(f"git {arguments[0]} failed. {completed.stderr.strip()}", 2)
    return completed.stdout


def check_start(root: Path, plan_path: Path) -> None:
    """Refuse to start outside git or with uncommitted changes. Seams's own plan, report and .seams folder are fine."""
    try:
        git(root, "rev-parse", "--verify", "HEAD")
    except ApplyRefused as error:
        raise ApplyRefused("seams apply needs a git repository with at least one commit.", 2) from error
    changed = uncommitted(root, plan_path)
    if changed:
        listed = ", ".join(changed[:5]) + (" and more" if len(changed) > 5 else "")
        raise ApplyRefused(f"The working tree has uncommitted changes ({listed}). Commit or stash them, then run "
                           "seams apply again. Nothing was changed.", 1)


def uncommitted(root: Path, plan_path: Path) -> list[str]:
    """Return the paths with uncommitted changes, untracked ones too, leaving out Seams's own files.

    Those are the plan file, the HTML report seams score writes at the repo root and the .seams folder.
    """
    top = Path(git(root, "rev-parse", "--show-toplevel").strip())
    allowed = {_relative(plan_path, top), _relative(root / "seams-report.html", top)}
    seams_folder = _relative(root / ".seams", top) + "/"
    changed, entries = [], iter(git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all").split("\0"))
    for entry in entries:
        path = entry[3:]
        if entry[:1] in ("R", "C"):
            next(entries, None)  # A rename or copy is followed by its old path, which has no status of its own.
        if entry and path not in allowed and not path.startswith(seams_folder):
            changed.append(path)
    return changed


def _relative(path: Path, top: Path) -> str:
    """Return a path relative to the repository top, with forward slashes."""
    return Path(os.path.realpath(path)).relative_to(os.path.realpath(top)).as_posix()


def apply_moves(root: Path, moves: list[Move], config: ProofSettings, now: datetime | None = None,
                change: Change | None = None, extra: tuple[Step, ...] = (),
                checked: frozenset[str] = frozenset(), move_published: bool = False,
                skip: frozenset[str] = frozenset(), link: bool = False, proven: Baseline | None = None) -> ApplyReport:
    """Prove the start, move each module on a new branch in a scratch worktree, prove the tip, then switch to it.

    *change* makes the commits in the scratch worktree. By default it moves and commits one plan module at a time.
    The moves still tell the proof which definitions to compare and which old imports to check. *extra* adds proof
    steps that run on the branch tip only, such as standalone-install for a new package.

    The developer's own checkout is never touched until every move has worked and the proof has passed. Failing
    tests on the starting commit refuse the start with no branch made. On any later failure the scratch worktree
    goes away, the branch is renamed seams/failed-<date-time> and ApplyFailed says what stopped. *checked* lists
    files whose imports by a runtime name the developer has read and found never load the project's own code.
    *skip* names proof checks to leave out, and *link* lets the scratch copy use the installed node_modules folders.
    *proven* is the start a run of several applies already proved, so the tests run once per apply and not twice.
    """
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    top = Path(git(root, "rev-parse", "--show-toplevel").strip())
    start_commit = git(root, "rev-parse", "HEAD").strip()
    start_branch = git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    branch = _free_branch(root, f"seams/apply-{stamp}")
    report = ApplyReport(branch, start_branch, start_commit)
    scratch = Path(tempfile.mkdtemp(prefix="seams-apply-"))
    tree = scratch / "tree"
    work = tree / _relative(root, top) if _relative(root, top) != "." else tree
    before = report.before = _start_proof(root, scratch, tree, work, start_commit, moves, config, link, proven)
    try:
        _start_branch(root, tree, work, report, link)
        (change or (lambda tip, name, made: _commit_all(
            tip, moves, name, made, checked, move_published)))(work, branch, report)
        report.proof = verify(work, moves, config, before, extra, skip)
        if not report.proof.passed:
            raise ProofFailed(report.proof)
    except BaseException as error:
        raise _roll_back(root, scratch, tree, report, stamp, error) from error
    with _no_interrupt():
        _remove_worktree(root, scratch, tree)
        git(root, "switch", "--quiet", branch)
    return report


def _start_branch(root: Path, tree: Path, work: Path, report: ApplyReport, link: bool) -> None:
    """Clear away what the tests left in the scratch worktree and put it on the new branch."""
    _clean(tree)
    if link:
        _link_installed(root, work)
    git(tree, "switch", "--quiet", "-c", report.branch)
    report.fallback_identity = not _has_git_identity(tree)


def _roll_back(root: Path, scratch: Path, tree: Path, report: ApplyReport, stamp: str,
               error: BaseException) -> ApplyFailed:
    """Drop the scratch worktree and keep the branch as seams/failed-<date-time>, then return ApplyFailed to raise.

    The developer's checkout was never touched, so this is all a rollback needs. A second Ctrl-C cannot stop it.
    The failed branch is empty when Ctrl-C came before the branch was made. When the rollback cannot finish,
    ApplyFailed exits 2 with the starting commit and the commands that finish it.
    """
    failed = f"seams/failed-{stamp}"
    try:
        with _no_interrupt():
            _remove_worktree(root, scratch, tree)
            failed = ""
            if _branch_exists(root, report.branch):
                failed = _free_branch(root, f"seams/failed-{stamp}")
                _rename_branch(root, report.branch, failed)
    except (ApplyRefused, OSError) as problem:
        return ApplyFailed(f"{_failure_text(error)} {_unfinished(report, scratch, tree, failed, problem)}",
                           report.branch, report.proof, 2)
    return ApplyFailed(_failure_text(error), failed, report.proof)


def _rename_branch(root: Path, old: str, new: str) -> None:
    """Rename a local branch."""
    git(root, "branch", "--quiet", "-m", old, new)


def _unfinished(report: ApplyReport, scratch: Path, tree: Path, failed: str, problem: Exception) -> str:
    """Say that the rollback did not finish, where the start is and the commands that finish it by hand."""
    back = (f"git switch --detach {report.start_commit}" if report.start_branch == "HEAD"
            else f"git switch {report.start_branch}")
    return (f"The rollback did not finish ({problem}). Your checkout was not changed. It started on "
            f"{report.start_branch} at commit {report.start_commit}. To finish by hand run {back}, then "
            f"git worktree remove --force {tree}, then git branch -m {report.branch} {failed}, then delete "
            f"the folder {scratch} if it is still there.")


@contextmanager
def _no_interrupt() -> Iterator[None]:
    """Ignore Ctrl-C while a short git step runs, so a rollback or the final switch is never left half done."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


def _start_proof(root: Path, scratch: Path, tree: Path, work: Path, start_commit: str, moves: list[Move],
                 config: ProofSettings, link: bool = False, proven: Baseline | None = None) -> Baseline:
    """Run the proof on the starting commit in a detached scratch worktree, before any branch exists.

    Any failure here removes the worktree and refuses the start, so nothing is branched or changed.
    """
    try:
        git(root, "worktree", "add", "--quiet", "--detach", str(tree), start_commit)
        if link:
            _link_installed(root, work)
        return proven or baseline(work, moves, config)
    except BaseException as error:
        _remove_worktree(root, scratch, tree)
        if isinstance(error, ProofNotStarted):
            raise ApplyRefused(f"{error} Apply refused, nothing was branched or changed.", 1) from error
        if isinstance(error, KeyboardInterrupt):
            raise ApplyRefused("The apply was interrupted before any move. Nothing was branched or changed.",
                               1) from error
        if isinstance(error, ApplyRefused):
            raise
        raise ApplyRefused(f"The proof crashed on the starting commit. {type(error).__name__}: {error} "
                           "Nothing was branched or changed.", 2) from error


def _link_installed(root: Path, work: Path) -> None:
    """Link each installed node_modules folder into the scratch copy, which git leaves out, so the tests can run there.

    In a monorepo node_modules also holds links to the project's own packages. Those must lead to the scratch copy, or the
    tests would run the code from before the change.
    """
    for folder, children, _ in os.walk(root):
        if "node_modules" in children:
            place = work / Path(folder).relative_to(root) / "node_modules"
            if place.parent.is_dir() and not place.exists():
                _link_modules(root, work, Path(folder) / "node_modules", place)
        children[:] = [child for child in children if child != "node_modules" and not child.startswith(".")]


def _link_modules(root: Path, work: Path, installed: Path, place: Path) -> None:
    """Link one node_modules folder whole, or entry by entry when some entries are the project's own packages."""
    entries = [item for entry in installed.iterdir()
               for item in (entry.iterdir() if entry.name.startswith("@") and entry.is_dir() else [entry])]
    own = {entry: home for entry in entries if entry.is_symlink() and (home := _own_package(root, entry)) is not None}
    if not own:
        place.symlink_to(installed, target_is_directory=True)
        return
    for entry in entries:
        link = place / entry.relative_to(installed)
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(work / own[entry] if entry in own else entry, target_is_directory=entry.is_dir())


def _own_package(root: Path, entry: Path) -> Path | None:
    """Return where a linked package lives in the project, or None when it came from a registry."""
    top, home = Path(os.path.realpath(root)), Path(os.path.realpath(entry))
    if not home.is_relative_to(top) or "node_modules" in home.relative_to(top).parts:
        return None
    return home.relative_to(top)


def _clean(tree: Path) -> None:
    """Put the scratch worktree back to the starting commit, dropping anything the proof commands wrote."""
    git(tree, "reset", "--quiet", "--hard")
    git(tree, "clean", "-ffdxq")


def _branch_exists(root: Path, name: str) -> bool:
    """Say whether a local branch has this name."""
    return subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"], cwd=root,
                          capture_output=True, check=False).returncode == 0


def _failure_text(error: BaseException) -> str:
    """Say in plain words why the apply stopped."""
    if isinstance(error, ProofInterrupted):
        return f"The apply was interrupted during the {error.step} step of the proof."
    if isinstance(error, KeyboardInterrupt):
        return "The apply was interrupted while moving code."
    if isinstance(error, ProofFailed):
        return f"The proof failed at {_and(error.result.failed())}."
    if isinstance(error, (MoveError, ApplyRefused)):
        return str(error)
    return f"The apply crashed. {type(error).__name__}: {error}"


def _commit_all(work: Path, moves: list[Move], branch: str, report: ApplyReport,
                checked: frozenset[str] = frozenset(), move_published: bool = False) -> None:
    """Move and commit one module at a time, so each commit holds only that module's moves.

    A module of JS or TS definitions goes to the Node helper, and Python ones never start Node.
    """
    for plan_move in moves:
        script = is_js(plan_move.target)
        patterns = [f"*{suffix}" for suffix in JS_SUFFIXES] if script else ["*.py"]
        files = sorted(path for path in git(work, "ls-files", "-z", "--", *patterns).split("\0") if path)
        try:
            mover = move_js if script else move
            arguments = (work, files, plan_move, checked)
            mover(*arguments if script else (*arguments, move_published))
        except MoveError as error:
            raise _named(error, plan_move.module) from error
        git(work, "add", "--all", "--", ".")
        git_commit(work, report, "--allow-empty",
            "-m", _message(plan_move, branch))
        report.modules.append({
            "name": plan_move.module, "file": plan_move.target, "moved": plan_move.count,
            "files": sorted(path for path in git(work, "show", "--name-only", "--format=", "HEAD").splitlines()
                            if path),
            "commit": git(work, "rev-parse", "HEAD").strip(),
        })


def _named(error: MoveError, module: str) -> MoveError:
    """Return the error with the module that stopped named first, so the developer knows which move broke."""
    text = str(error)
    return error if text.startswith("Cannot move module ") else MoveError(f"Cannot move module {module}. {text}")


def _message(plan_move: Move, branch: str) -> str:
    """Write a commit message that says what moved, with the trailer undo looks for."""
    if plan_move.count:
        title = f"Move {plan_move.count} definition{'s' if plan_move.count != 1 else ''} into {plan_move.module}"
    else:
        title = f"Module {plan_move.module} needs no move"
    purpose = plan_move.purpose.strip()
    return f"{title}\n\n{purpose}\n\n{TRAILER}: {branch}\n" if purpose else f"{title}\n\n{TRAILER}: {branch}\n"


def _has_git_identity(root: Path) -> bool:
    """Say whether git can make a commit without Seams supplying its local fallback identity."""
    result = subprocess.run(["git", "var", "GIT_AUTHOR_IDENT"], cwd=root, capture_output=True, encoding="utf-8",
                            check=False)
    return result.returncode == 0 and bool(result.stdout.strip())


FALLBACK_IDENTITY = ("-c", "user.name=seams", "-c", "user.email=seams@localhost")
FALLBACK_NOTE = "Git had no author identity. Seams committed as seams <seams@localhost>."


def commit_arguments(report: ApplyReport) -> tuple[str, ...]:
    """Return git config arguments which give identity-less repositories a safe local commit author."""
    return FALLBACK_IDENTITY if report.fallback_identity else ()


def identity_arguments(root: Path) -> tuple[str, ...]:
    """Return the fallback identity arguments when git in *root* has no author identity, else nothing."""
    return () if _has_git_identity(root) else FALLBACK_IDENTITY


def git_commit(work: Path, report: ApplyReport, *arguments: str) -> None:
    """Commit without hooks, using Seams's local identity only when git has none configured."""
    git(work, *commit_arguments(report), "-c", f"core.hooksPath={os.devnull}", "commit", "--quiet",
        "--no-verify", *arguments)


def _and(names: list[str]) -> str:
    """Join names as a, b and c."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _free_branch(root: Path, name: str) -> str:
    """Return the name, or the name with -2, -3 and so on when a branch already has it."""
    candidate, number = name, 1
    while _branch_exists(root, candidate):
        number += 1
        candidate = f"{name}-{number}"
    return candidate


def _remove_worktree(root: Path, scratch: Path, tree: Path) -> None:
    """Remove the scratch worktree and its folder, leaving no temp files behind."""
    if tree.exists():
        subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=root, capture_output=True,
                       check=False)
    shutil.rmtree(scratch, ignore_errors=True)
    subprocess.run(["git", "worktree", "prune"], cwd=root, capture_output=True, check=False)
