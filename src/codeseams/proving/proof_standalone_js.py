"""The standalone-install step for a JavaScript or TypeScript package: pack it, install it alone and run its tests."""

from __future__ import annotations

import json
import os
import posixpath
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from codeseams.js_files.js_helper import find_node, run_helper
from codeseams.js_files.js_paths import SpecifierResolver
from codeseams.packaging.package_js_spec import _manifests, npm_command
from codeseams.proving.proof import Check
from codeseams.proving.proof_commands import Ran, tail
from codeseams.proving.proof_standalone import (
    NO_TESTS,
    OFFLINE,
    TIMEOUT,
    Outcome,
    no_tests_outcome,
    outcome_check,
)
from codeseams.proving.standalone_env import Clock, InstallFailed, TimedOut
from codeseams.proving.standalone_npm import install_tarball, node_environment
from codeseams.proving.standalone_runners import NODE, Runner, choose_runner, is_js_test, read_report, runner_command
from codeseams.source_files import JS_SUFFIXES, _walk

LEAKS = "The package imports repository code from outside itself."
_PROBE = "await import(process.argv[1]);\n"
_NOT_FOUND = re.compile(r"Cannot find (?:module|package) '([^']+)'")


@dataclass(frozen=True)
class JsTarget:
    """The npm package the step proves: its folder, its package name and whether Node can load it as written.

    Node follows only imports that name their real file, so a package written with bare paths or with `.js` for
    `.ts` files needs the developer's own test runner to load it.
    """

    folder: str
    name: str
    node_loads: bool = True


@dataclass(frozen=True)
class _Place:
    """Where the step installed the package: the scratch folder, the empty project and the installed copy."""

    scratch: Path
    project: Path
    installed: Path


def js_standalone_check(work: Path, target: JsTarget, no_tests_ok: bool = False, timeout: float = TIMEOUT) -> Check:
    """Pack the package, install the tarball into an empty project in the system temp folder and run its tests.

    The project is deleted whether the step passes, fails or runs out of time.
    """
    clock = Clock(timeout)
    tests = moved_js_tests(work, target)
    offending = js_offending_imports(work, target)
    if offending:
        outcome = Outcome("fail", LEAKS, offending=offending)
    elif not tests and not no_tests_ok:
        outcome = no_tests_outcome()
    else:
        outcome = _in_empty_project(work, target, tests, no_tests_ok, clock)
    return outcome_check(outcome, clock.seconds())


def _in_empty_project(work: Path, target: JsTarget, tests: list[str], no_tests_ok: bool, clock: Clock) -> Outcome:
    """Pack, install, import and test, then delete the scratch folder whatever happened."""
    scratch = Path(tempfile.mkdtemp(prefix="seams-standalone-"))
    try:
        npm = npm_command()
        if npm is None:
            raise InstallFailed("npm is not installed, so Seams could not pack and install the package on its own. "
                                "Install npm, then run seams apply again.")
        package = _read_json(work / target.folder / "package.json")
        runner = choose_runner(package, _read_json(work / "package.json"))
        installed = install_tarball(scratch, work / target.folder, npm, _extras(package, runner), clock)
        place = _Place(scratch, scratch / "project", installed)
        return _probe_and_test(work, target, tests, no_tests_ok, runner, place, clock)
    except TimedOut:
        return Outcome("fail", f"timed out after {clock.limit:g} s.")
    except InstallFailed as error:
        return Outcome(OFFLINE if error.offline else "fail", str(error))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _probe_and_test(work: Path, target: JsTarget, tests: list[str], no_tests_ok: bool, runner: Runner,
                    place: _Place, clock: Clock) -> Outcome:
    """Import the installed package by its name when Node can load it, then run the moved tests."""
    node = find_node()
    probed = runner.name == NODE and target.node_loads
    if probed:
        imported = clock.run([node, "--input-type=module", "-e", _PROBE, target.name], place.installed,
                             node_environment())
        if not imported.passed:
            return _import_failed(imported, work, target, place)
    if not tests:
        done = "packed, installed and imported" if probed else "packed and installed"
        return Outcome("pass", f"The package {done} alone. Passed with {NO_TESTS}, because --no-tests-ok was given.")
    return _run_tests(node, work, target, tests, no_tests_ok, runner, place, clock)


def _run_tests(node: str, work: Path, target: JsTarget, tests: list[str], no_tests_ok: bool, runner: Runner,
               place: _Place, clock: Clock) -> Outcome:
    """Run the moved tests inside the installed copy with the chosen runner, then read its report."""
    report = place.scratch / ("report.json" if runner.name == "jest" else "report.xml")
    command = runner_command(runner, node, place.project, place.installed, tests, report)
    ran = clock.run(command, place.installed, node_environment())
    run, passed, failing = read_report(runner, report, place.installed, target.folder)
    if run == 0 and ran.passed:
        return Outcome("pass", f"Passed with {NO_TESTS}, because --no-tests-ok was given.") if no_tests_ok \
            else no_tests_outcome()
    if ran.passed and not failing:
        return Outcome("pass", f"The package packed and installed alone, and its tests passed against the "
                               f"installed copy with {_runner_name(runner)}.", run, passed)
    written = report.read_bytes() if report.is_file() else b""
    offending = _missing_repository_code(ran.stdout + ran.stderr + written, work, target, place)
    said = (LEAKS if offending else "Tests failed against the installed copy." if failing else
            f"{_runner_name(runner)} {ran.outcome()}. {tail(ran)}".rstrip(". ") + ".")
    return Outcome("fail", said, run, passed, offending, failing)


def _runner_name(runner: Runner) -> str:
    """Name the runner in plain words."""
    return "Node's test runner" if runner.name == NODE else runner.name


def _extras(package: dict, runner: Runner) -> list[str]:
    """Return the package's own devDependencies and the test runner, as npm install arguments."""
    listed = package.get("devDependencies")
    dev = [f"{name}@{wanted}" for name, wanted in sorted(listed.items())] if isinstance(listed, dict) else []
    names = {item.rpartition("@")[0] for item in dev}
    return dev + [item for item in runner.install if runner.name not in names]


def _import_failed(ran: Ran, work: Path, target: JsTarget, place: _Place) -> Outcome:
    """Fail when the installed package does not import, naming repository code it reached for if that is why."""
    offending = _missing_repository_code(ran.stdout + ran.stderr, work, target, place)
    if offending:
        return Outcome("fail", LEAKS, offending=offending)
    return Outcome("fail", f"import(\"{target.name}\") {ran.outcome()} in the empty project. {tail(ran)}"
                   .rstrip(". ") + ".")


def _missing_repository_code(output: bytes, work: Path, target: JsTarget, place: _Place) -> list[str]:
    """Return what a failed run could not find that lives in the repository: one of its packages or a path out."""
    said = output.decode("utf-8", errors="replace")
    names = repository_packages(work, target)
    inside = place.installed.resolve().as_posix() + "/"
    found = []
    for missing in dict.fromkeys(_NOT_FOUND.findall(said)):
        text = missing.replace("\\", "/").removeprefix("file://")
        if _package_name(text) in names or (text.startswith("/") and not text.startswith(inside)):
            shown = text[len(place.project.resolve().as_posix()) + 1:] if text.startswith("/") else text
            found.append(f"{shown} (not importable outside the repository)")
    return found


def moved_js_tests(work: Path, target: JsTarget) -> list[str]:
    """Return the test files that moved into the package, as paths inside its folder."""
    return [path[len(target.folder) + 1:] for path in _package_files(work, target)
            if is_js_test(path[len(target.folder) + 1:])]


def js_offending_imports(work: Path, target: JsTarget) -> list[str]:
    """Scan the package's code and tests for imports of repository code outside the package.

    A relative import that climbs out of the package folder, a tsconfig alias that reaches a repository file
    outside it and an import of another package of the repository all count, inside functions and test mocks too.
    """
    files = _package_files(work, target)
    if not files:
        return []
    texts = {path: (work / path).read_text(encoding="utf-8", errors="replace") for path in files}
    answer = run_helper("packages", {"files": [{"path": path, "text": text} for path, text in texts.items()]})
    known = {path.relative_to(work).as_posix() for path in _walk(work, JS_SUFFIXES)}
    resolver = SpecifierResolver(work, known)
    names = repository_packages(work, target)
    found = []
    for item in answer.get("files", []):
        for specifier in dict.fromkeys(entry["from"] for entry in item.get("imports", [])):
            if _leaves(item["path"], specifier, target, resolver, names):
                found.append(f"{specifier} in {item['path']} line {_line(texts[item['path']], specifier)}")
    return found


def _leaves(path: str, specifier: str, target: JsTarget, resolver: SpecifierResolver, names: set[str]) -> bool:
    """Say whether one import reaches repository code outside the package."""
    inside = target.folder + "/"
    if specifier.startswith("."):
        return not posixpath.normpath(posixpath.join(posixpath.dirname(path), specifier)).startswith(inside)
    if _package_name(specifier) in names:
        return True
    resolved = resolver.resolve(path, specifier)
    return resolved is not None and not posixpath.normpath(resolved).startswith(inside)


def repository_packages(work: Path, target: JsTarget) -> set[str]:
    """Return the names of the repository's other npm packages, the root's included."""
    names = set()
    for manifest in [work / "package.json", *_manifests(work)]:
        if manifest.parent.relative_to(work).as_posix() == target.folder:
            continue
        name = _read_json(manifest).get("name")
        if isinstance(name, str) and name and name != target.name:
            names.add(name)
    return names


def _package_files(work: Path, target: JsTarget) -> list[str]:
    """Return every JS and TS file in the package folder, outside node_modules, as repository paths."""
    folder = work / target.folder
    found = []
    for directory, children, files in os.walk(folder):
        children[:] = sorted(child for child in children if child != "node_modules" and not child.startswith("."))
        found += [(Path(directory) / name).relative_to(work).as_posix() for name in sorted(files)
                  if name.endswith(JS_SUFFIXES)]
    return found


def _package_name(specifier: str) -> str:
    """Return the npm package a bare specifier names, scope included."""
    parts = specifier.split("/")
    return "/".join(parts[:2]) if specifier.startswith("@") else parts[0]


def _line(text: str, specifier: str) -> int:
    """Return the first line that names the specifier in quotes, or 1."""
    for number, line in enumerate(text.splitlines(), start=1):
        if any(f"{quote}{specifier}{quote}" in line for quote in "\"'`"):
            return number
    return 1


def _read_json(path: Path) -> dict:
    """Read a JSON object from a file, or an empty one."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
