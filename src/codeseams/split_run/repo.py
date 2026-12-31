"""Run seams split on a file, a folder, a whole project or a link to one."""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any, TextIO

from codeseams.applying.apply import ApplyFailed, ApplyRefused, check_start, git
from codeseams.exits import ExitCode
from codeseams.folder_sorting.folders import crowded_folders
from codeseams.js_files.js_helper import HelperError
from codeseams.model_rules import forecast, spend
from codeseams.model_rules.cost_cap import CostCapReached
from codeseams.model_rules.model_groups import CallGroups
from codeseams.model_rules.settings import Settings
from codeseams.model_rules.spend import TokenLimitReached
from codeseams.models import ModelError
from codeseams.proving.proof import Baseline, ProofConfigError
from codeseams.running.asks import split_asks
from codeseams.source_files import is_js, physical_line_count, source_paths
from codeseams.split.link import fetch, read_link
from codeseams.split.reasons import SplitRefused
from codeseams.split.tests_guess import guess_tests
from codeseams.split_run.run import NO_MODEL, analyse_file, levels_for, run_split, split_file

SHOWN = 25  # rows before the table is cut short
_SAY = {"split": "split it", "your_call": "your call", "leave": "leave it", "no_proof": "no tests to prove it",
        "ships_alone": "used as one file"}


def run_target(cwd: Path, target: str, options: dict[str, Any], settings: Any, groups: Callable[[], CallGroups | None],
               stdout: TextIO, stderr: TextIO) -> ExitCode:
    """Find out what the target is and report on it, then split what is worth splitting."""
    try:
        link = read_link(target) if target else None
        if link:
            root, new = fetch(link, cwd)
            print(f"{'Copied' if new else 'Using the copy of'} {link.name} {'into' if new else 'in'} {root}. Nothing in it was run.",
                  file=stderr)
            # The project's own settings could name commands to run, so a link never reads them.
            if (meter := spend.active()) is not None:
                meter.move_to(root)
            settings, target, options = _only_mine(settings), link.file, {**options, "link": True}
        else:
            root = cwd
    except SplitRefused as error:
        print(f"{error}.", file=stderr)
        return ExitCode.TOOL_ERROR
    settings = with_tests(settings, options.get("tests"))
    if target and not (root / target).is_dir():
        options = {**options, "report": bool(options.get("report")) or _untrusted(options, target)}
        settings = settings if options.get("link") else with_guess(settings, root, is_js(target))
        return run_split(root, target, options, settings, groups, stdout, stderr)
    return _run_repo(root, target, options, settings, groups, stdout, stderr)


def _only_mine(settings: Any) -> Settings:
    values = {key: value for key, value in dict(settings.values).items() if key != "proof"}
    return Settings(values, settings.source)


def with_tests(settings: Any, command: str | None) -> Any:
    """Set the test command to use, when one was given."""
    if not command:
        return settings
    proof = {**(settings.get("proof") or {}), "test_command": command}
    return replace(settings, values={**dict(settings.values), "proof": proof})


def with_guess(settings: Any, root: Path, script: bool) -> Any:
    """Use the tests the project already has when no command is set."""
    if (settings.get("proof") or {}).get("test_command"):
        return settings
    return with_tests(settings, guess_tests(root, script))


def _untrusted(options: dict[str, Any], file: str) -> bool:
    """Say whether splitting this file would run code from a link nobody agreed to run. --tests is the agreement."""
    return bool(options.get("link")) and not options.get("tests") and not (is_js(file) and options.get("force"))


def _run_repo(root: Path, folder: str, options: dict[str, Any], settings: Any, groups: Callable[[], CallGroups | None],
              stdout: TextIO, stderr: TextIO) -> ExitCode:
    limit = settings.get("max_file_lines", 1000)
    sizes = {path.relative_to(root).as_posix(): physical_line_count(path.read_text(encoding="utf-8", errors="replace"))
             for path in source_paths(root, settings)}
    big = sorted((name for name, lines in sizes.items() if lines > limit and _under(name, folder)), key=lambda name: -sizes[name])
    with ThreadPoolExecutor(4) as pool:
        rows = list(pool.map(lambda name: _row(root, name, sizes[name]), big))
    as_json, wanted = bool(options.get("as_json")), [row for row in rows if _wanted(row, bool(options.get("force")))]
    if not as_json:
        print("\n".join(_table(root.name, sizes, rows, limit)), file=stdout, flush=True)
    results: list[dict[str, Any]] = []
    code = ExitCode.CLEAN
    go = [] if options.get("report") else [row for row in wanted if not _untrusted(options, row["file"])]
    if go:
        code = _split_each(root, go, options, settings, groups, results, stdout if not as_json else stderr, stderr)
    if as_json:
        print(json.dumps({"project": root.name, "files": len(sizes), "lines": sum(sizes.values()), "big": rows,
                          "split": results}, indent=2), file=stdout)
    else:
        print("\n".join([*_crowded(sizes), *_ending(root, rows, wanted, results, options)]), file=stdout)
    return code


def _under(name: str, folder: str) -> bool:
    place = Path(folder).as_posix() if folder else "."
    return place == "." or name.startswith(f"{place.removeprefix('./')}/")


def _row(root: Path, name: str, lines: int) -> dict[str, Any]:
    """Report on one big file. A file Seams can't read is a row that says so, and never stops the rest."""
    try:
        report = analyse_file(root, name, {})
    except (SplitRefused, HelperError, SyntaxError, OSError, UnicodeDecodeError) as error:
        return {"file": name, "lines": lines, "verdict": "unreadable", "after_free": lines, "after_force": lines, "say": str(error)}
    long = report.get("long_functions", [])
    return {"file": name, "lines": report["lines"], "verdict": report["verdict"], "after_free": report["after_free"],
            "after_force": report["after_force"], "say": report["say"], "long_functions": long}


def _wanted(row: dict[str, Any], force: bool) -> bool:
    if row["verdict"] in ("nothing_to_do", "unreadable"):
        return False
    return row["verdict"] == "split" or (force and row["after_force"] < row["lines"])


def _table(name: str, sizes: dict[str, int], rows: list[dict[str, Any]], limit: int) -> list[str]:
    many = f"{len(rows)} of them {'is' if len(rows) == 1 else 'are'} over {limit:,} lines."
    lines = [f"{name} has {len(sizes):,} code files and {sum(sizes.values()):,} lines. {many}"]
    if not rows:
        return lines
    lines += ["", "     now   split  forced"]
    for row in rows[:SHOWN]:
        forced = f"{row['after_force']:>6,}" if row["after_force"] < row["after_free"] else "     -"
        free = f"{row['after_free']:>6,}" if row["after_free"] < row["lines"] else "     -"
        lines.append(f"  {row['lines']:>6,}  {free}  {forced}  {row['file']}, {_word(row)}")
    if len(rows) > SHOWN:
        lines.append(f"  and {len(rows) - SHOWN} more. --json lists them all.")
    return lines


def _word(row: dict[str, Any]) -> str:
    if row["verdict"] in _SAY:
        return _SAY[row["verdict"]]
    if row["verdict"] == "unreadable":
        return "Seams couldn't read it"
    return "mostly very long functions, name the file to see a map" if row.get("long_functions") else "nothing in it is big enough to move"


def _crowded(sizes: dict[str, int]) -> list[str]:
    """Point at the folders with too many files, which a split can't help."""
    found = crowded_folders(list(sizes))
    if not found:
        return []
    shown = ", ".join(f"{folder} ({count})" for folder, count in found[:3])
    more = f" and {len(found) - 3} more" if len(found) > 3 else ""
    return ["", f"Crowded folders by number of code files, {shown}{more}. seams folders suggests subfolders for them."]


def _split_each(root: Path, rows: list[dict[str, Any]], options: dict[str, Any], settings: Any,
                groups: Callable[[], CallGroups | None], results: list[dict[str, Any]], out: TextIO, stderr: TextIO) -> ExitCode:
    """Split one file after another on one branch. A file that fails its proof is left as it was and the next one goes on."""
    try:
        models = _ready(root, rows, options, groups)
    except (ApplyRefused, SplitRefused) as error:
        print(f"\n{str(error).rstrip('.')}. Nothing was changed.", file=stderr)
        return ExitCode(getattr(error, "code", ExitCode.TOOL_ERROR))
    stopped = False
    began, proven = git(root, "rev-parse", "--abbrev-ref", "HEAD").strip(), {}
    for number, row in enumerate(rows, 1):
        print(f"\nSplitting {row['file']}, {number} of {len(rows)}.", file=out, flush=True)
        try:
            results.append(_split_or_leave(root, row, options, settings, models, began, proven))
        except (CostCapReached, TokenLimitReached) as error:
            if not any("after" in item for item in results):
                raise
            print(f"  Left as it was. {error}", file=out, flush=True)  # what is already split stays, each file proven on its own
            stopped = True
            break
        print(f"  {_result_line(row, results[-1])}", file=out, flush=True)
    print("\n".join(["", *models.lines()]), file=out)
    if stopped:
        return ExitCode.STOPPED_AT_CAP
    return ExitCode.CLEAN if any("after" in item for item in results) else ExitCode.PROBLEMS_FOUND


def _ready(root: Path, rows: list[dict[str, Any]], options: dict[str, Any], groups: Callable[[], CallGroups | None]) -> CallGroups:
    """Check that the splitting can start, and say what it will take. Returns the models to ask."""
    if not forecast.only():
        check_start(root, root / "seams.plan.toml")
    models = groups()
    if models is None or not models.has("plan"):
        raise SplitRefused(NO_MODEL)
    forecast.before([ask for row in rows for ask in _asks(root, row["file"], options)], models)
    return models


def _split_or_leave(root: Path, row: dict[str, Any], options: dict[str, Any], settings: Any, models: CallGroups, began: str,
                    proven: dict[bool, Baseline]) -> dict[str, Any]:
    """Split one file and say what came of it, or why it was left as it was."""
    name, script = row["file"], is_js(row["file"])
    ready = settings if options.get("link") else with_guess(settings, root, script)
    try:
        return {"file": name, **_one(root, name, options, ready, models, began, proven, script)}
    except (CostCapReached, TokenLimitReached):
        raise
    except (ApplyRefused, ApplyFailed, SplitRefused, ProofConfigError, HelperError, ModelError, ValueError, SyntaxError) as error:
        return {"file": name, "failed": str(error), "branch": getattr(error, "failed_branch", "")}


def _result_line(row: dict[str, Any], result: dict[str, Any]) -> str:
    """Say in one line how a file came out."""
    if "failed" in result:
        kept = f" The attempt is on branch {result['branch']}." if result["branch"] else ""
        return f"Left as it was. {result['failed']}{kept}"
    return f"{row['lines']:,} to {result['after']:,} lines, and {len(result['files'])} new files. {result['proof']}"


def _asks(root: Path, name: str, options: dict[str, Any]) -> list[forecast.Ask]:
    """The calls one file will take. A file whose methods can't be read here says so when its turn comes."""
    try:
        return split_asks(root, analyse_file(root, name, {}), levels_for(options.get("force"), is_js(name)))
    except (SplitRefused, HelperError, SyntaxError, ValueError):
        return []


def _one(root: Path, name: str, options: dict[str, Any], settings: Any, models: CallGroups, began: str,
         proven: dict[bool, Baseline], script: bool) -> dict[str, Any]:
    report = analyse_file(root, name, {})  # read again, since an earlier split may have changed what this file imports
    done, made, tested = split_file(root, report, levels_for(options.get("force"), script), settings, models, proven.get(script))
    proven[script] = done.before
    if done.start_branch not in (began, "HEAD"):
        git(root, "branch", "--quiet", "-d", done.start_branch)  # its commits are all on the new branch
    text = (root / name).read_text(encoding="utf-8")
    return {"after": physical_line_count(text), "files": made["files"], "edits": len(made["edits"]), "branch": done.branch, "began": began,
            "proof": "The tests give the same result." if tested else "No test proved it."}


def _ending(root: Path, rows: list[dict[str, Any]], wanted: list[dict[str, Any]], results: list[dict[str, Any]],
            options: dict[str, Any]) -> list[str]:
    done = [item for item in results if "after" in item]
    if done:
        return ["", f"Split {len(done)} of {len(results)} files, on branch {done[-1]['branch']}, one commit each.",
                f"git switch {done[-1]['began']} goes back. On the branch, seams undo takes out the last one."]
    if results:
        return ["", "Nothing was changed on your branch."]
    forceable = [row for row in rows if row["verdict"] != "split" and _wanted(row, True)]
    lines = [""]
    if options.get("link") and (wanted or forceable):
        return lines + _next_for_link(root, rows, wanted, forceable)
    if wanted:
        lines.append(f"seams split would split {len(wanted)} of these.")
    elif rows:
        lines.append("None of these is worth splitting as it stands." if not options.get("force") else "Force can't make any of these smaller.")
    if forceable and not options.get("force"):
        lines.append(f"--force would {'also ' if wanted else ''}split {len(forceable)} that Seams would leave alone. It works on a new branch, so you can look first.")
    return lines if len(lines) > 1 else []


def _next_for_link(root: Path, rows: list[dict[str, Any]], wanted: list[dict[str, Any]], forceable: list[dict[str, Any]]) -> list[str]:
    script = is_js((wanted or forceable)[0]["file"])
    tests = guess_tests(root, script)
    flag = "" if wanted else " --force"
    return ["Splitting for real runs the project's tests, so install the project first. Then",
            f"  cd {root.name}", f"  seams split{flag}",
            f"It looks like the tests run with {tests}. --tests changes that." if tests else "Add --tests \"COMMAND\" to say how its tests run."]
