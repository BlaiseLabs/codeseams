"""Run seams apply --package: make an agreed candidate a uv or npm workspace package on a new branch and prove it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TextIO

from codeseams.apply import (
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
from codeseams.apply_cli import _failed
from codeseams.exits import ExitCode
from codeseams.js_helper import HelperError
from codeseams.move_files import MoveError
from codeseams.package_js import find_js_packages
from codeseams.package_js_make import make_js_package
from codeseams.package_js_spec import JsSpec, js_moves, js_package_spec
from codeseams.package_make import make_package
from codeseams.package_map import PackageMapError
from codeseams.package_map_file import MAP_FILE, write_map
from codeseams.package_spec import START_VERSION, Spec, chosen, moves, python_spec
from codeseams.packages import find_packages
from codeseams.proof import NO_OUTPUT_WARNING, ProofConfigError, ProofSettings, Step, proof_settings, save
from codeseams.proof_standalone import STEP, Target, standalone_check
from codeseams.proof_standalone_js import JsTarget, js_standalone_check
from codeseams.usage import Usage


def run_package_apply(root: Path, wanted: str, settings: object, as_json: bool, output: TextIO,
                      no_tests_ok: bool = False) -> ExitCode:
    """Make the package and prove it, installing it alone too. Refusals and failures go to *output*, the report to stdout."""
    try:
        check_start(root, root / "seams.plan.toml")
        config = proof_settings(settings)
        spec = _spec(root, settings, wanted, output)
        planned = js_moves(spec) if isinstance(spec, JsSpec) else moves(root, spec)
        report = apply_moves(root, planned, config, change=lambda work, branch, made: _commit(
            work, spec, branch, made), extra=_extra(spec, config, no_tests_ok), link=True)
    except HelperError as error:
        print(f"{error} Nothing was changed.", file=output)
        return ExitCode.TOOL_ERROR
    except ProofConfigError as error:
        print(f"{error}", file=output)
        return ExitCode.TOOL_ERROR
    except ApplyRefused as error:
        print(f"{error}", file=output)
        return ExitCode(error.code)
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
        print("\n".join(package_lines(report, saved.relative_to(root).as_posix())))
    return ExitCode.CLEAN


def _spec(root: Path, settings: object, wanted: str, output: TextIO) -> Spec | JsSpec:
    """Find the agreed candidate among the Python and the JS or TS ones and work out its package.

    Node starts only when the repository holds JS or TS files, so a Python repository never needs it.
    """
    index, candidates, _ = find_packages(root, settings)
    scan = find_js_packages(root, settings, lambda message: print(message, file=output))
    facts = chosen([*candidates, *scan.candidates], wanted)
    if facts.unit.language == "python":
        return python_spec(root, settings, index, facts)
    return js_package_spec(root, scan, facts)


def _extra(spec: Spec | JsSpec, config: ProofSettings, no_tests_ok: bool) -> tuple[Step, ...]:
    """Return the standalone-install step: uv and a fresh environment for Python, npm pack for JS or TS."""
    if isinstance(spec, JsSpec):
        packed = JsTarget(spec.folder, spec.dist, spec.style == "exact")
        return ((STEP, lambda work: js_standalone_check(work, packed, no_tests_ok)),)
    alone = Target(spec.folder, spec.source, spec.import_name)
    return ((STEP, lambda work: standalone_check(work, alone, config.python, no_tests_ok)),)


def _commit(work: Path, spec: Spec | JsSpec, branch: str, report: ApplyReport) -> None:
    """Make the package and update PACKAGES.md, as one commit with the trailer undo looks for."""
    try:
        (make_js_package if isinstance(spec, JsSpec) else make_package)(work, spec)
        write_map(work)
    except (OSError, UnicodeDecodeError, PackageMapError, HelperError) as error:
        raise MoveError(f"Making the package stopped ({error}).") from error
    # The scratch copy borrows the installed packages through a link, and an ignore rule for a folder misses a link.
    git(work, "add", "--all", "--", ".", ":(exclude,glob)**/node_modules")
    warns = "marks each name @deprecated" if isinstance(spec, JsSpec) else "warns"
    message = (f"Make {spec.candidate} the package {spec.dist}\n\n{spec.use}\n\n"
               f"The old path {spec.old_module} re-exports it and {warns}.\n\n{TRAILER}: {branch}\n")
    git_commit(work, report, "-m", message)
    report.package = {
        "name": spec.dist, "language": getattr(spec, "language", "python"), "import": spec.import_name,
        "folder": spec.folder, "from": spec.candidate, "install": _install_hint(spec),
        "old_path": spec.old_module, "version": START_VERSION, "public_names": list(spec.names),
        "dependencies": list(spec.dependencies),
        "files": sorted(path for path in git(work, "show", "--name-only", "--format=", "HEAD").splitlines() if path),
        "commit": git(work, "rev-parse", "HEAD").strip(),
    }


def package_lines(report: ApplyReport, saved: str) -> list[str]:
    """Say what apply made and what the proof showed, in plain words."""
    made = report.package or {}
    count = len(made.get("public_names", []))
    lines = [f"Made branch {report.branch} from {report.start_branch} at {report.start_commit[:7]}.",
             (f"Made the package {made.get('name')} in {made.get('folder')} from {made.get('from')}, with {count} "
             f"public name{'s' if count != 1 else ''}. Import it as {made.get('import')}."),
             (f"The old path {made.get('old_path')} still works. Each name it re-exports is marked @deprecated "
              f"and names {made.get('name')}." if made.get("language") == "javascript" else
              f"The old path {made.get('old_path')} still works and warns that it moved."),
             f"{MAP_FILE} now says what each package is for.",
             str(made.get("install", ""))]
    if report.fallback_identity:
        lines.insert(1, FALLBACK_NOTE)
    lines += report.proof.lines()
    lines += [f"The proof is saved in {saved}.", Usage().line(),
              f"You are on {report.branch} now. git switch {report.start_branch} goes back."]
    return lines


def _install_hint(spec: Spec | JsSpec) -> str:
    """Say how the developer installs the package into their own checkout."""
    if isinstance(spec, JsSpec):
        return "Run npm install to link the package into node_modules."
    return "Run uv sync to install the package into your environment."
