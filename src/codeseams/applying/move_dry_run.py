"""List every blocker seams apply would hit by running each plan move on a scratch copy, changing nothing."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from codeseams.applying.apply import plan_move
from codeseams.js_files.js_helper import HelperError
from codeseams.moves.move_files import Blocker, MoveError
from codeseams.moves.move_python import Move
from codeseams.planning.plan_check import Module
from codeseams.source_files import JS_SUFFIXES, SOURCE_SUFFIXES, every_code_path, is_js

_CONFIG_FILES = ("pyproject.toml", "setup.cfg", "package.json", "jsconfig.json")
_WHERE = re.compile(r"(\S+) line (\d+) ")
_PREFIX = re.compile(r"^Cannot move module \S+\. ")
FALLBACK_CHANGE = "Change the plan so this module leaves that code where it is."


@dataclass(frozen=True)
class Blocked:
    """One blocker and the plan module whose move meets it."""

    module: str
    blocker: Blocker

    def text(self) -> str:
        """Say the module, where the blocker is and what to change."""
        return f"Module {self.module} cannot move. {self.blocker.text()}"

    def as_json(self) -> dict[str, object]:
        """Return the blocker as plain data."""
        return {"module": self.module, "file": self.blocker.file, "line": self.blocker.line,
                "problem": self.blocker.problem, "change": self.blocker.change}


@dataclass
class DryRun:
    """The blockers met and how many of the plan's modules were tried before the time ran out."""

    blocked: list[Blocked] = field(default_factory=list)
    tried: int = 0
    total: int = 0

    def lines(self) -> list[str]:
        """Say each blocker once, naming every module that meets it, in plan order."""
        modules: dict[Blocker, list[str]] = {}
        for item in self.blocked:
            names = modules.setdefault(item.blocker, [])
            if item.module not in names:
                names.append(item.module)
        return [_line(names, blocker) for blocker, names in modules.items()]


def _line(names: list[str], blocker: Blocker) -> str:
    """Say which modules cannot move and why."""
    if len(names) == 1:
        return f"Module {names[0]} cannot move. {blocker.text()}"
    return f"Modules {', '.join(names[:-1])} and {names[-1]} cannot move. {blocker.text()}"


def find_blockers(root: Path, modules: list[Module], skip: frozenset[str] = frozenset(),
                  checked: frozenset[str] = frozenset(), deadline: float | None = None,
                  move_published: bool = False) -> DryRun:
    """Run every module's move in plan order on a scratch copy and return each blocker met, in plan order.

    A module that meets a blocker is put back and the next one runs on the code as it was, so one blocker never
    hides another module's. Modules named in *skip* already have a plan problem and are not tried. No module starts
    after *deadline*, a time.monotonic() value. Node starts only when a module holds JS or TS definitions.
    """
    trying = [module for module in modules if module.name not in skip]
    result = DryRun(total=len(trying))
    scratch = Path(tempfile.mkdtemp(prefix="seams-check-"))
    try:
        copy = _Copy(root, scratch, _code_files(root))
        homes: dict[tuple[str, str], str] = {}
        for module in trying:
            if deadline is not None and time.monotonic() > deadline:
                break
            result.blocked.extend(
                Blocked(module.name, blocker) for blocker in _try(copy, module, homes, checked, move_published))
            result.tried += 1
        return result
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _try(copy: _Copy, module: Module, homes: dict[tuple[str, str], str], checked: frozenset[str],
         move_published: bool) -> list[Blocker]:
    """Run one module's move on the copy and return its blockers, putting the copy back when there are any."""
    try:
        move = plan_move(module, homes)
        arguments = (copy.root, copy.files(move.target), move, checked)
        copy.keep(_mover(move)(*arguments, **({} if is_js(move.target) else {"move_published": move_published})))
    except MoveError as error:
        copy.restore()
        return list(error.blockers) or [_from_text(str(error))]
    except HelperError:
        raise
    except Exception as error:  # noqa: BLE001 - a crash is listed as a blocker, since apply would crash there too
        copy.restore()
        return [Blocker("", 0, f"The mover crashed on this module. {type(error).__name__}: {error}",
                        "This is a bug in Seams. Please report it with the module's members.")]
    return []


def _mover(move: Move) -> Callable[..., list[str]]:
    """Return the Python mover, or the JS one for a module of JS or TS definitions."""
    if is_js(move.target):
        from codeseams.moves.move_js import move_js

        return move_js
    from codeseams.moves.move_python import move as move_python

    return move_python


def _from_text(message: str) -> Blocker:
    """Turn a mover message with no blocker attached into one, finding the file and line when it names them."""
    text = _PREFIX.sub("", message)
    where = _WHERE.search(text)
    file, line = (where.group(1), int(where.group(2))) if where else ("", 0)
    return Blocker(file, line, text, FALLBACK_CHANGE)


class _Copy:
    """A scratch copy of the code files that a move may change, and a snapshot to put it back."""

    def __init__(self, root: Path, scratch: Path, paths: list[str]) -> None:
        self.root = scratch
        self.saved: dict[str, bytes] = {}
        for path in paths:
            target = scratch / path
            target.parent.mkdir(parents=True, exist_ok=True)
            if path.endswith(SOURCE_SUFFIXES) or _is_config(path):
                self.saved[path] = (root / path).read_bytes()
                target.write_bytes(self.saved[path])

    def files(self, target: str) -> list[str]:
        """Return the copy's files in the target's language, as apply hands them to the mover."""
        suffixes = JS_SUFFIXES if is_js(target) else (".py",)
        return sorted(path for path in self.saved if path.endswith(suffixes))

    def keep(self, changed: list[str]) -> None:
        """Take the files a move changed or made into the snapshot."""
        for path in changed:
            if (self.root / path).is_file():
                self.saved[path] = (self.root / path).read_bytes()

    def restore(self) -> None:
        """Put back every file as the snapshot has it and remove files the failed move made."""
        for file in [path for path in self.root.rglob("*") if path.is_file()]:
            relative = file.relative_to(self.root).as_posix()
            if relative not in self.saved:
                file.unlink()
            elif file.read_bytes() != self.saved[relative]:
                file.write_bytes(self.saved[relative])


def _is_config(path: str) -> bool:
    """Say whether a root file tells the movers how imports resolve or what the package publishes."""
    return "/" not in path and (path in _CONFIG_FILES or (path.startswith("tsconfig") and path.endswith(".json")))


def _code_files(root: Path) -> list[str]:
    """Return the files apply would see, tracked or not yet tracked, or every code file outside git.

    Every listed file's folder is made in the copy, so a module file that would clash with a folder still does.
    """
    listed = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root,
                            capture_output=True, encoding="utf-8", check=False)
    if listed.returncode == 0:
        return sorted({path for path in listed.stdout.split("\0") if path and (root / path).is_file()})
    found = {path.relative_to(root).as_posix() for path in every_code_path(root)}
    return sorted(found | {name for name in _CONFIG_FILES if (root / name).is_file()})
