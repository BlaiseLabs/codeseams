"""Run seams apply from the command line, then print and save its proof."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TextIO

from codeseams.applying.apply import (
    FALLBACK_NOTE,
    ApplyFailed,
    ApplyRefused,
    ApplyReport,
    apply_moves,
    check_start,
    plan_moves,
)
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import NodeMissing, find_node
from codeseams.moves.move_files import MoveError
from codeseams.planning.plan_check import PlanFileError, read_plan
from codeseams.proving.proof import NO_OUTPUT_WARNING, ProofConfigError, ProofResult, proof_settings, save
from codeseams.model_rules.runtime import PythonMissing, find_python
from codeseams.source_files import is_js
from codeseams.model_rules.usage import Usage


def run_apply(root: Path, plan_name: str, settings: object, as_json: bool, output: TextIO,
              move_published: bool = False) -> ExitCode:
    """Move the code and prove it. Refusals and failures go to *output*, the report to stdout."""
    path = root / plan_name
    modules = read_plan(path)
    try:
        check_start(root, path)
        config = proof_settings(settings)
        checked = frozenset(settings.get("runtime_imports_checked", []) if hasattr(settings, "get") else [])
        report = apply_moves(root, plan_moves(modules), config, checked=checked, move_published=move_published)
    except ProofConfigError as error:
        print(f"{error}", file=output)
        return ExitCode.TOOL_ERROR
    except ApplyRefused as error:
        print(f"{error}", file=output)
        return ExitCode(error.code)
    except MoveError as error:
        print(f"{error} Nothing was changed.", file=output)
        return ExitCode.PROBLEMS_FOUND
    except ApplyFailed as error:
        return _failed(root, error, as_json, output)
    except KeyboardInterrupt:
        print("The apply was interrupted before it started. Nothing was changed.", file=output)
        return ExitCode.PROBLEMS_FOUND
    saved = save(root, report.proof, {"branch": report.branch, "rolled_back": False})
    if as_json:
        print(json.dumps(report.as_json(), indent=2))
        if NO_OUTPUT_WARNING in report.proof.lines():
            print(NO_OUTPUT_WARNING, file=output)
    else:
        print_apply(report, saved.relative_to(root).as_posix())
    return ExitCode.CLEAN


def missing_runtime(root: Path, plan_name: str) -> str:
    """Return what to install when the plan places code whose language runtime is missing, else nothing.

    JS and TS members need Node. Python members need Python, which only the npm build can lack. A plan that cannot
    be read gives nothing here, so the plan check reports it. Python plans never look for Node.
    """
    try:
        modules = read_plan(root / plan_name)
    except PlanFileError:
        return ""
    paths = {member.partition("::")[0] for module in modules for member in module.members}
    try:
        if any(is_js(path) for path in paths):
            find_node()
        if any(not is_js(path) for path in paths):
            find_python()
    except (NodeMissing, PythonMissing) as error:
        return f"{error} Nothing was changed."
    return ""


def _failed(root: Path, error: ApplyFailed, as_json: bool, output: TextIO) -> ExitCode:
    """Report a rolled back apply. It names the failed step and the branch that keeps the partial work."""
    if error.proof is not None:
        _show_proof(root, error.proof, as_json, {"branch": error.failed_branch, "rolled_back": error.code == 1,
                                                 "failed_steps": error.proof.failed()})
    if error.code != 1:
        print(f"{error}", file=output)
    elif error.failed_branch:
        print(f"{error} Nothing was changed on your branch. The partial work is kept on branch "
              f"{error.failed_branch} for a look.", file=output)
    else:
        print(f"{error} Nothing was changed and no branch was kept.", file=output)
    return ExitCode(error.code)


def _show_proof(root: Path, proof: ProofResult, as_json: bool, extra: dict[str, object]) -> None:
    """Save a failed proof and print it, as lines or as JSON."""
    saved = save(root, proof, extra)
    if as_json:
        print(json.dumps({**extra, "proof": proof.as_json()}, indent=2))
        return
    for line in proof.lines():
        print(line)
    print(f"The proof is saved in {saved.relative_to(root).as_posix()}.")


def print_apply(report: ApplyReport, saved: str) -> None:
    """Say what apply did and what the proof showed, in plain words."""
    print(f"Made branch {report.branch} from {report.start_branch} at {report.start_commit[:7]}.")
    if report.fallback_identity:
        print(FALLBACK_NOTE)
    for module in report.modules:
        if module["moved"]:
            moved, files = module["moved"], len(module["files"])
            print(f"Module {module['name']}. Moved {moved} definition{'s' if moved != 1 else ''} into "
                  f"{module['file']}, changing {files} file{'s' if files != 1 else ''}.")
        else:
            print(f"Module {module['name']}. Nothing to move, so its commit is empty.")
    for line in report.proof.lines():
        print(line)
    print(f"The proof is saved in {saved}.")
    print(Usage().line())
    print(f"You are on {report.branch} now. git switch {report.start_branch} goes back.")
