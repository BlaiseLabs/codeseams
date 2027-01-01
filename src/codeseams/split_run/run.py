"""Say why a file can or can't be split, then split it on a new branch, prove it and allow no test edits."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, TextIO

from codeseams.applying.apply import (
    FALLBACK_NOTE,
    TRAILER,
    ApplyFailed,
    ApplyRefused,
    ApplyReport,
    apply_moves,
    check_start,
    git,
    git_commit,
)
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError
from codeseams.model_rules import forecast
from codeseams.model_rules.cost_cap import CostCapReached, CostCapUnpriced
from codeseams.model_rules.model_groups import CallGroups
from codeseams.model_rules.spend import SpendNotKept, TokenLimitReached
from codeseams.models import ModelError, ask_json
from codeseams.proving.proof import Baseline, Check, ProofConfigError, ProofSettings, Step, proof_settings, save
from codeseams.running.asks import split_asks
from codeseams.source_files import is_js
from codeseams.split.blockers import analyse, code_root
from codeseams.split.class_check import ClassCheckFailed, class_check
from codeseams.split.force import force_levels
from codeseams.split.js_reasons import FORCE as JS_FORCE
from codeseams.split.js_report import js_analyse
from codeseams.split.js_split import check_pieces, js_propose, js_split
from codeseams.split.loose import split_loose
from codeseams.split.pieces import move_pieces
from codeseams.split.propose import propose
from codeseams.split.python_split import import_alone, split_all
from codeseams.split.reasons import SplitRefused
from codeseams.split.report import show
from codeseams.split.shared_pieces import lower_shared
from codeseams.split.test_guard import changed_tests
from codeseams.split.tests_guess import project_python
from codeseams.split.verdict import LONG_FILE

PLAN_TOKENS = 12_000
LIMITS = (CostCapReached, CostCapUnpriced, TokenLimitReached, SpendNotKept)
NO_MODEL = "seams split needs a model to group the code by job. Set one in [tool.seams.model], or start Ollama or LM Studio."
JS_NAMES = {"private": "hidden", "protected": "hidden"}


def run_split(root: Path, file: str, options: dict[str, Any], settings: Any, groups: Callable[[], CallGroups | None],
              stdout: TextIO, stderr: TextIO) -> ExitCode:
    """Report on one file, and split it when that is a good idea or when --force says to do it anyway."""
    path = _inside(root, file)
    if path is None:
        print(f"There is no file {file} in this project.", file=stderr)
        return ExitCode.TOOL_ERROR
    try:
        levels = levels_for(options.get("force"), is_js(path))
        report = analyse_file(root, path, options)
    except (SplitRefused, HelperError, SyntaxError) as error:
        print(f"{error}", file=stderr)
        return ExitCode.TOOL_ERROR
    as_json = bool(options.get("as_json"))
    if not as_json and not forecast.only():
        print(show(report), file=stdout)
    stop = _stop_here(report, levels, bool(options.get("report")))
    if stop is not None:
        if as_json:
            print(json.dumps({"report": report, "split": None}, indent=2), file=stdout)
        elif stop:
            print(f"\n{stop}", file=stdout)
        return ExitCode.CLEAN
    return _split(root, report, levels, settings, groups, as_json, stdout, stderr)


def _inside(root: Path, file: str) -> str | None:
    path = Path(os.path.realpath(root / file))
    top = Path(os.path.realpath(root))
    return path.relative_to(top).as_posix() if path.is_file() and path.is_relative_to(top) else None


def levels_for(asked: str | None, script: bool) -> set[str]:
    """What force covers. Plain --force is everything Seams knows how to force, and names narrow it."""
    if asked is None:
        return set()
    if not script:
        return force_levels(asked)
    names = {JS_NAMES.get(word, word) for word in (item.strip().replace("-", "_") for item in asked.split(",")) if word}
    if names & {"all"}:
        return set(JS_FORCE)
    if names - set(JS_FORCE):
        raise SplitRefused(f"Can't force {', '.join(sorted(names - set(JS_FORCE)))} in JavaScript or TypeScript. "
                           "Use --force for everything, or --force=private.")
    return names


def analyse_file(root: Path, path: str, options: dict[str, Any]) -> dict[str, Any]:
    only = tuple(options.get("classes") or ())
    if is_js(path):
        return js_analyse(root, path, only)
    cover = options.get("cover")
    return analyse(root, path, list(only), Path(cover) if cover else None)


def _stop_here(report: dict[str, Any], levels: set[str], only_report: bool) -> str | None:
    """Return what to say when nothing will be split, or None to go ahead."""
    if only_report:
        return ""
    if report["verdict"] == "nothing_to_do":
        return "Nothing was changed."
    if levels or report["verdict"] == "split":
        return None
    name = report["file"]
    return f"Nothing was changed. seams split {name} --force splits it anyway, on a new branch, so you can see the result."


def _split(root: Path, report: dict[str, Any], levels: set[str], settings: Any, groups: Callable[[], CallGroups | None],
           as_json: bool, stdout: TextIO, stderr: TextIO) -> ExitCode:
    """Split the file and print what was done, or say why nothing was."""
    try:
        if not forecast.only():
            check_start(root, root / "seams.plan.toml")
            _proof(root, settings, bool(levels))
        models = groups()
        if models is None or not models.has("plan"):
            raise SplitRefused(NO_MODEL)
        forecast.before(split_asks(root, report, levels), models)
        done, made, tested = split_file(root, report, levels, settings, models)
    except (ApplyRefused, ApplyFailed) as error:
        return _failed(error, stderr)
    except (SplitRefused, ProofConfigError, HelperError, ModelError, ValueError) as error:
        print(f"{str(error).rstrip('.')}. Nothing was changed.", file=stderr)
        return ExitCode.TOOL_ERROR
    if as_json:
        print(json.dumps({"report": report, "split": made, **done.as_json(), **models.as_json()}, indent=2), file=stdout)
    else:
        print("\n".join(["", *_done(root, report, done, made, tested), *models.lines()]), file=stdout)
    return ExitCode.CLEAN


def split_file(root: Path, report: dict[str, Any], levels: set[str], settings: Any, models: CallGroups,
               proven: Baseline | None = None) -> tuple[ApplyReport, dict[str, Any], bool]:
    """Do one split on a new branch in a scratch copy, prove it there, then switch to it. Say what was made and if tests ran."""
    made: dict[str, Any] = {}
    config, tested = _proof(root, settings, bool(levels))
    start, ask = git(root, "rev-parse", "HEAD").strip(), _asker(models)
    try:
        done = apply_moves(root, [], config, skip=frozenset({"cycles", "syntax trees", "old imports", *([] if tested else ["tests"])}), link=True,
                           change=lambda work, branch, applied: _change(work, branch, applied, report, levels, ask, made),
                           extra=_steps(report, config, start, made), proven=proven)
    except ApplyFailed as error:
        if isinstance(error.__cause__, LIMITS):
            raise _stopped(root, error, start) from None
        raise
    save(root, done.proof, {"branch": done.branch, "rolled_back": False})
    return done, made, tested


def _stopped(root: Path, error: ApplyFailed, start: str) -> BaseException:
    """Return the limit that stopped the split, with the branch it had only just started taken away again."""
    kept = error.failed_branch
    if kept and git(root, "rev-parse", kept).strip() == start:
        git(root, "branch", "--quiet", "-D", kept)  # it holds nothing beyond the commit the split started from
    return error.__cause__ or error


def _proof(root: Path, settings: Any, forced: bool) -> tuple[ProofSettings, bool]:
    """Read the proof commands. With no test command only --force goes ahead, and the result says nothing tested it.

    With no Python set, the project's own virtual environment is used, since it has what the project imports.
    """
    try:
        config = proof_settings(settings)
        own = "" if (settings.get("proof") or {}).get("python") else project_python(root)
        return (replace(config, python=own) if own else config), True
    except ProofConfigError:
        table = settings.get("proof", {}) if hasattr(settings, "get") else {}
        if not forced or (isinstance(table, dict) and "test_command" in table):
            raise
        return ProofSettings([os.environ.get("COMSPEC", "cmd"), "/c", "exit 0"] if os.name == "nt" else ["true"]), False


def _asker(models: CallGroups) -> Callable[[str], dict[str, Any]]:
    model = models.model("plan")
    return lambda text: ask_json(model, [{"role": "user", "content": text}], schema={"type": "object"}, max_tokens=PLAN_TOKENS)


def _change(work: Path, branch: str, applied: ApplyReport, report: dict[str, Any], levels: set[str],
            ask: Callable[[str], dict[str, Any]], made: dict[str, Any]) -> None:
    """Make the split in the scratch copy and commit only the files it wrote."""
    changed = _change_js if report.get("language") == "js" else _change_python
    try:
        made.update(changed(work, report, levels, ask))
    except SplitRefused as error:
        raise ApplyRefused(f"{str(error).rstrip('.')}.", ExitCode.PROBLEMS_FOUND) from error
    paths = [path for path in git(work, "ls-files", "-z", "--modified", "--others", "--exclude-standard").split("\0")
             if path and not path.startswith(".seams/") and not (work / path).is_symlink()]
    if not paths:
        raise SplitRefused("The plan left nothing big enough to move.")
    git(work, "add", "--", *paths)
    names = ", ".join(item["class"] for item in made["classes"]) or report["file"]
    git_commit(work, applied, "-m", f"Split {names} into smaller files\n\nMethods and functions moved unchanged, apart from "
               f"{len(made['edits'])} listed edits.\n\n{TRAILER}: {branch}\n")


def _change_js(work: Path, report: dict[str, Any], levels: set[str], ask: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
    before = (work / report["file"]).read_bytes().decode("utf-8")
    classes = js_split(work, js_propose(work, report, bool(levels), ask))
    helpers = [name for item in classes for name in item["files"] if name != report["file"]]
    fresh = js_analyse(work, report["file"], tuple(item["name"] for item in report["classes"])) if helpers else report
    pieces = [] if report["commonjs"] else move_pieces(work, fresh, ask, helpers)
    files = sorted({*helpers, *(item["file"] for item in pieces)})
    checked = check_pieces(work, report["file"], before, files, classes)
    problems = [problem for item in classes for problem in item["problems"]] + checked["problems"]
    if problems:
        raise SplitRefused("The split lost or changed code, so it was dropped. " + ". ".join(problems[:5]))
    return {"classes": classes, "pieces": pieces, "edits": [edit for item in classes for edit in item["edits"]], "files": files,
            "members": sum(item["members"] for item in classes), "definitions": checked["definitions"]}


def _change_python(work: Path, report: dict[str, Any], levels: set[str], ask: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
    def text(question: str) -> str:
        return json.dumps(ask(question))

    if report.get("loose"):
        done = split_loose(work, report["file"], text)
        return {"classes": [], "pieces": done["modules"], "edits": [], "files": sorted(done["files"]), "members": 0,
                "moved": done["moved"], "gone": done["gone"]}
    plans = [propose(work, report["file"], item["name"], levels, text) for item in report["classes"]]
    plans = [plan for plan in plans if plan["parts"]]
    if not plans:
        raise SplitRefused("The plan left no group big enough to move")
    done = split_all(work, plans)
    lowered = lower_shared(work, done, text)
    folder = Path(report["file"]).parent
    files = [part["module"] for item in done for part in item["parts"]]
    files += [(folder / f"{item['module']}.py").as_posix() for item in lowered["modules"]]
    edits = [edit for item in done for edit in [*item["forced_edits"], *item.get("typing_edits", [])]]
    return {"classes": done, "pieces": lowered["modules"], "edits": edits, "files": sorted(files), "members": 0}


def _steps(report: dict[str, Any], config: ProofSettings, start: str, made: dict[str, Any]) -> tuple[Step, ...]:
    """The checks a split adds to the proof. No test may change, and every member must be where it was with the same code."""
    return (("tests unchanged", lambda work: _tests_unchanged(work, start)),
            ("same code", lambda work: _same_code(work, report, config, start, made)))


def _tests_unchanged(work: Path, start: str) -> Check:
    changed = changed_tests(work, start, untracked=False)  # the split is committed, so what is left is caches
    if changed:
        names = ", ".join(f"{item['file']} ({item['kind']})" for item in changed[:5])
        return Check("tests unchanged", "fail", f"{len(changed)} test files changed. {names}.", changed)
    return Check("tests unchanged", "pass", "No test file or test setting changed.")


def _same_code(work: Path, report: dict[str, Any], config: ProofSettings, start: str, made: dict[str, Any]) -> Check:
    if report.get("language") == "js":
        return Check("same code", "pass", f"{made['members']} class members and {made['definitions']} loose definitions "
                     "compared, each one still there with the same code.")
    _, dotted = code_root(work, report["file"])
    try:
        found = class_check(work, start, dotted.split(".")[0], config.python, made["classes"])
    except ClassCheckFailed as error:
        return Check("same code", "fail", f"The classes could not be loaded to compare them. {error}")
    alone = import_alone(work, made["files"], config.python)
    gone = {f"{dotted}.{name} can no longer be imported from {dotted}" for name in made.get("gone", [])}
    problems = [item for item in found["problems"] if item not in gone] + [f"{item} (when loaded first)" for item in alone]
    if problems:
        return Check("same code", "fail", f"{len(problems)} problems. {'. '.join(problems[:5])}.", problems)
    if "moved" in made:
        return Check("same code", "pass", f"{made['moved']} definitions moved and the rest stayed, each one the same.")
    return Check("same code", "pass", f"{found['classes']} classes and {found['attributes']:,} of their members compared, "
                 "each one the same.")


def _failed(error: ApplyRefused | ApplyFailed, stderr: TextIO) -> ExitCode:
    kept = getattr(error, "failed_branch", "")
    where = f" The attempt is kept on branch {kept} for a look." if kept else ""
    print(f"{error} Nothing was changed on your branch.{where}", file=stderr)
    proof = getattr(error, "proof", None)
    if proof is not None:
        print("\n".join(proof.lines()), file=stderr)
    return ExitCode(error.code)


def _done(root: Path, report: dict[str, Any], applied: ApplyReport, made: dict[str, Any], tested: bool) -> list[str]:
    """Say what the split did, every kind of edit it made and what proved it."""
    before, name = report["lines"], report["file"]
    after = _lines_at(root, applied.branch, name)
    lines = ["RESULT", f"  {name} went from {before:,} to {after:,} lines, on branch {applied.branch}."]
    lines += [f"  {_lines_at(root, applied.branch, path):>6,}  {path}" for path in made["files"]]
    counts: dict[str, int] = {}
    for edit in made["edits"]:
        counts[edit.get("why", "return type")] = counts.get(edit.get("why", "return type"), 0) + 1
    words = ", ".join(f"{count} {_EDIT_WORDS.get(why, why)}" for why, count in sorted(counts.items(), key=lambda item: -item[1]))
    lines.append(f"  Edits inside the code. {words or 'None'}.")
    lines += [f"  {path} is still long. seams split {path} can split it again." for path in made["files"]
              if "moved" in made and _lines_at(root, applied.branch, path) > LONG_FILE]
    if made.get("gone"):
        lines.append(f"  {len(made['gone'])} names nothing else here read from {Path(name).name} can no longer be imported from it. --json lists them.")
    if applied.fallback_identity:
        lines.append(f"  {FALLBACK_NOTE}")
    lines += [f"  {line.strip()}" for line in applied.proof.lines()]
    if not tested:
        lines.append("  No test command is set, so no test proved this. Try it before you keep it.")
    return [*lines, f"  git switch {applied.start_branch} goes back, and seams undo on this branch takes it out."]


_EDIT_WORDS = {
    "this_type": "methods told TypeScript what this is", "hidden": "members no longer marked private or protected",
    "listed": "list of the public methods that moved, for the type checker",
    "calls_super": "constructor calls super() because its class now has a parent", "hands_self": "casts of self", "swapped": "names read through the original file",
    "private": "private names written in full", "own_file": "values read through the original file", "return type": "return types",
}


def _lines_at(root: Path, branch: str, path: str) -> int:
    prefix = git(root, "rev-parse", "--show-prefix").strip()
    shown = subprocess.run(["git", "show", f"{branch}:{prefix}{path}"], cwd=root, capture_output=True, check=False)
    return shown.stdout.count(b"\n")
