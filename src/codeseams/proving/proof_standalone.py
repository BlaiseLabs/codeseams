"""The standalone-install proof step: install a new package alone, outside the tree, and run the tests that moved."""

from __future__ import annotations

import ast
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

from codeseams.moves.move_paths import canonical_name
from codeseams.packaging.package_index import is_test_file
from codeseams.proving.proof import Check, python_files
from codeseams.proving.proof_commands import Ran, tail
from codeseams.proving.standalone_env import TEST_RUNNER, Clock, InstallFailed, TimedOut, clean_environment, install

STEP = "standalone-install"
TIMEOUT = 300
NO_TESTS = "no tests moved with this package"
OFFLINE = "skipped offline"
NO_TESTS_COLLECTED = 5
_IMPORT_PROBE = ("import importlib, sys\nmodule = importlib.import_module(sys.argv[1])\n"
                 "[getattr(module, name) for name in getattr(module, '__all__', [])]\n")
_NOT_FOUND = re.compile(r"No module named '([^']+)'")


@dataclass(frozen=True)
class Target:
    """The package the step proves: its folder, the folder of its code and its import name."""

    folder: str
    source: str
    import_name: str


@dataclass
class Outcome:
    """What the step found, turned into one proof check at the end."""

    status: str
    said: str
    tests_run: int = 0
    tests_passed: int = 0
    offending: list[str] = field(default_factory=list)
    failing: list[str] = field(default_factory=list)


def standalone_check(work: Path, target: Target, python: str, no_tests_ok: bool = False,
                     timeout: float = TIMEOUT) -> Check:
    """Install the package alone in a fresh environment in the system temp folder and run its moved tests there.

    The environment is deleted whether the step passes, fails or runs out of time.
    """
    clock = Clock(timeout)
    repository = repository_modules(work, target)
    tests = moved_tests(work, target)
    offending = offending_imports(work, target, repository)
    if offending:
        outcome = Outcome("fail", "The package imports repository code from outside itself.", offending=offending)
    elif not tests and not no_tests_ok:
        outcome = no_tests_outcome()
    else:
        outcome = _in_fresh_environment(work, target, python, bool(tests), no_tests_ok, repository, clock)
    return outcome_check(outcome, clock.seconds())


def _in_fresh_environment(work: Path, target: Target, python: str, has_tests: bool, no_tests_ok: bool,
                          repository: set[str], clock: Clock) -> Outcome:
    """Make the environment, install, import and test, then delete the environment whatever happened."""
    scratch = Path(tempfile.mkdtemp(prefix="seams-standalone-"))
    try:
        env_python = install(scratch, work / target.folder, python, has_tests, clock)
        imported = clock.run([str(env_python), "-I", "-c", _IMPORT_PROBE, target.import_name], scratch,
                             clean_environment())
        if not imported.passed:
            return _import_failed(imported, target, repository)
        if not has_tests:
            return Outcome("pass", f"The package installed and imported alone. Passed with {NO_TESTS}, "
                                   "because --no-tests-ok was given.")
        return _run_tests(env_python, scratch, target, no_tests_ok, repository, clock)
    except TimedOut:
        return Outcome("fail", f"timed out after {clock.limit:g} s.")
    except InstallFailed as error:
        return Outcome(OFFLINE if error.offline else "fail", str(error))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def no_tests_outcome() -> Outcome:
    """Fail because no test moved with the package, and say how to let it pass."""
    return Outcome("fail", f"{NO_TESTS}. Move tests into the package, or run seams apply again with --no-tests-ok.")


def _run_tests(env_python: Path, scratch: Path, target: Target, no_tests_ok: bool, repository: set[str],
               clock: Clock) -> Outcome:
    """Run the tests of the installed copy with pytest, from a folder outside the working tree."""
    report = scratch / "report.xml"
    command = [str(env_python), "-m", TEST_RUNNER, "-q", "-p", "no:cacheprovider", "-o", "addopts=",
               "--rootdir", str(scratch), f"--junitxml={report}", "--pyargs", target.import_name]
    ran = clock.run(command, scratch, clean_environment())
    if ran.code == NO_TESTS_COLLECTED:
        return Outcome("pass", f"Passed with {NO_TESTS}, because --no-tests-ok was given.") if no_tests_ok \
            else no_tests_outcome()
    run, passed, failing = _results(report, target.import_name)
    if ran.passed:
        return Outcome("pass", "The package installed alone and its tests passed against the installed copy.",
                       run, passed)
    offending = _missing_repository_modules(ran, repository)
    said = ("The package imports repository code from outside itself." if offending else
            "Tests failed against the installed copy." if failing else
            f"{TEST_RUNNER} {ran.outcome()}. {tail(ran)}".rstrip(". ") + ".")
    return Outcome("fail", said, run, passed, offending, failing)


def _results(report: Path, import_name: str) -> tuple[int, int, list[str]]:
    """Read pytest's JUnit report. Skipped tests do not count as run. Returns run, passed and the failing tests."""
    return junit_results(report, lambda case: _test_name(case, import_name))


def junit_results(report: Path, name_of: Callable[[ElementTree.Element], str]) -> tuple[int, int, list[str]]:
    """Read a JUnit report. Skipped tests do not count as run. Returns run, passed and the failing tests' names."""
    try:
        root = ElementTree.parse(report).getroot()
    except (OSError, ElementTree.ParseError):
        return 0, 0, []
    run = failed = 0
    failing = []
    for case in root.iter("testcase"):
        if case.find("skipped") is not None:
            continue
        run += 1
        if case.find("failure") is not None or case.find("error") is not None:
            failed += 1
            failing.append(name_of(case))
    return run, run - failed, failing


def _test_name(case: ElementTree.Element, import_name: str) -> str:
    """Name a test from the package, such as shop_textkit.test_clean::test_slug."""
    classname = case.get("classname", "")
    marker = f"{import_name}."
    inside = marker + classname.split(marker, 1)[1] if marker in classname else classname
    return f"{inside}::{case.get('name', '')}"


def _import_failed(ran: Ran, target: Target, repository: set[str]) -> Outcome:
    """Fail the step when the installed package does not import, naming a missing repository module if that is why."""
    offending = _missing_repository_modules(ran, repository)
    if offending:
        return Outcome("fail", "The package imports repository code from outside itself.", offending=offending)
    return Outcome("fail", f"import {target.import_name} {ran.outcome()} in the fresh environment. {tail(ran)}"
                   .rstrip(". ") + ".")


def _missing_repository_modules(ran: Ran, repository: set[str]) -> list[str]:
    """Return the repository modules a failed run could not import, as offending imports."""
    said = (ran.stdout + ran.stderr).decode("utf-8", errors="replace")
    names = sorted(set(_NOT_FOUND.findall(said)))
    return [f"{name} (not importable outside the repository)" for name in names if _is_repository(name, repository)]


def repository_modules(work: Path, target: Target) -> set[str]:
    """Return the dotted names of every Python file of the repository outside the package, packages included."""
    names = set()
    for path in python_files(work):
        if not path.startswith(target.folder + "/"):
            names.add(canonical_name(work, path))
    return {name for name in names if name}


def moved_tests(work: Path, target: Target) -> list[str]:
    """Return the test files that moved into the package: test_*.py, *_test.py and files under tests/."""
    return [path for path in python_files(work)
            if path.startswith(target.folder + "/") and is_test_file(path[len(target.folder) + 1:])]


def offending_imports(work: Path, target: Target, repository: set[str]) -> list[str]:
    """Scan the package's code and tests for imports of repository modules outside the package.

    Imports inside functions count. Relative imports stay inside the package, because apply refuses any that
    climb out. Names reached only through importlib strings are left to the import in the fresh environment.
    """
    found = []
    for path in python_files(work):
        if not path.startswith(target.folder + "/"):
            continue
        try:
            tree = ast.parse((work / path).read_bytes())
        except (OSError, SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            for name in _imported(node):
                if _is_repository(name, repository) and name.split(".")[0] != target.import_name:
                    found.append(f"{name} in {path} line {node.lineno}")
    return found


def _imported(node: ast.AST) -> list[str]:
    """Return the dotted names an absolute import statement may reach."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom) and not node.level and node.module:
        return [node.module, *(f"{node.module}.{alias.name}" for alias in node.names if alias.name != "*")]
    return []


def _is_repository(name: str, repository: set[str]) -> bool:
    """Say whether a dotted name is a repository module or sits under one."""
    parts = name.split(".")
    return any(".".join(parts[:end]) in repository for end in range(1, len(parts) + 1))


def outcome_check(outcome: Outcome, seconds: float) -> Check:
    """Turn the outcome into the proof check, with pass or fail, the test counts, the duration and what broke."""
    duration = round(seconds, 1)
    counts = f"{outcome.tests_run} test{'' if outcome.tests_run == 1 else 's'} ran, {outcome.tests_passed} passed"
    evidence = f"{outcome.said} {counts}, in {duration:.1f} s."
    if outcome.offending:
        evidence += f" Offending import: {'. '.join(_unique(outcome.offending))}."
    if outcome.failing:
        evidence += f" Failing test: {', '.join(outcome.failing)}."
    facts = {"tests_run": outcome.tests_run, "tests_passed": outcome.tests_passed, "seconds": duration,
             "offending_imports": outcome.offending, "failing_tests": outcome.failing}
    return Check(STEP, outcome.status, evidence, [*outcome.offending, *outcome.failing], facts)


def _unique(items: list[str]) -> list[str]:
    """Return the items once each, in order."""
    return list(dict.fromkeys(items))
