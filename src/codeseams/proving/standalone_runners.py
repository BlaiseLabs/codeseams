"""Choose the test runner for a JavaScript or TypeScript package, build its command and read its report."""

from __future__ import annotations

import json
import posixpath
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

from codeseams.proving.proof_standalone import junit_results
from codeseams.source_files import JS_SUFFIXES

NODE = "node"
VITEST = "vitest"
JEST = "jest"
_SECTIONS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")


@dataclass(frozen=True)
class Runner:
    """The runner that runs the moved tests: its name and, for a package runner, the range to install."""

    name: str
    wanted: str = ""

    @property
    def install(self) -> list[str]:
        """Return what npm installs for the runner. Node's own runner needs nothing."""
        return [f"{self.name}@{self.wanted}"] if self.name != NODE else []


def is_js_test(path: str) -> bool:
    """Say whether a path inside a package is a test file, as Jest finds them by default.

    That is *.test.* and *.spec.* files, and any JS or TS file under __tests__/. Mocks are not tests.
    """
    parts = path.split("/")
    name = parts[-1]
    if not name.endswith(JS_SUFFIXES) or "__mocks__" in parts[:-1] or name.endswith((".d.ts", ".d.mts", ".d.cts")):
        return False
    return ".test." in name or ".spec." in name or "__tests__" in parts[:-1]


def choose_runner(package: dict, root: dict) -> Runner:
    """Pick vitest, then jest, from the package's devDependencies and then the root's, else Node's own runner."""
    for name in (VITEST, JEST):
        for manifest, sections in ((package, ("devDependencies", "dependencies")), (root, _SECTIONS)):
            for section in sections:
                listed = manifest.get(section)
                if isinstance(listed, dict) and isinstance(listed.get(name), str):
                    return Runner(name, listed[name])
    return Runner(NODE)


def runner_command(runner: Runner, node: str, project: Path, installed: Path, files: list[str],
                   report: Path) -> list[str]:
    """Return the command that runs *files* of the installed copy and writes a report Seams can read."""
    if runner.name == NODE:
        return [node, "--test", "--test-reporter=junit", f"--test-reporter-destination={report}",
                "--test-reporter=spec", "--test-reporter-destination=stdout", *files]
    script = str(runner_script(project, runner.name))
    if runner.name == VITEST:
        return [node, script, "run", "--root", str(installed), "--reporter=junit", f"--outputFile={report}",
                "--passWithNoTests", *files]
    return [node, script, "--ci", "--rootDir", str(installed), "--json", f"--outputFile={report}",
            "--passWithNoTests", "--runTestsByPath", *files]


def runner_script(project: Path, name: str) -> Path:
    """Return the file a runner's `bin` names, so Node runs it the same way on every system."""
    folder = project / "node_modules" / name
    try:
        manifest = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return folder / "missing"
    found = manifest.get("bin")
    if isinstance(found, dict):
        found = found.get(name) or next(iter(found.values()), None)
    return folder / str(found or "missing")


def read_report(runner: Runner, report: Path, installed: Path, folder: str) -> tuple[int, int, list[str]]:
    """Return tests run, passed and the failing tests, named by their file in the repository and test name."""
    if runner.name == JEST:
        return _jest_results(report, installed, folder)
    return junit_results(report, lambda case: _junit_name(case, installed, folder))


def _junit_name(case: ElementTree.Element, installed: Path, folder: str) -> str:
    """Name a test from a JUnit case. Node puts the file in `file`, vitest in `classname`."""
    where = case.get("file") or case.get("classname") or ""
    name = case.get("name", "")
    inside = _inside(where, installed, folder)
    return inside if where == name or inside.endswith(f"/{name}") else f"{inside}::{name}"


def _jest_results(report: Path, installed: Path, folder: str) -> tuple[int, int, list[str]]:
    """Read Jest's JSON report. Pending and todo tests do not count. A file that fails to load counts as one."""
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0, 0, []
    run = passed = 0
    failing = []
    for suite in data.get("testResults", []):
        where = _inside(str(suite.get("name", "")), installed, folder)
        cases = [case for case in suite.get("assertionResults", []) if case.get("status") in ("passed", "failed")]
        if not cases and suite.get("status") == "failed":
            run += 1
            failing.append(where)
        for case in cases:
            run += 1
            if case["status"] == "passed":
                passed += 1
            else:
                failing.append(f"{where}::{case.get('fullName') or case.get('title', '')}")
    return run, passed, failing


def _inside(where: str, installed: Path, folder: str) -> str:
    """Turn a path in the installed copy, absolute or relative to it, into the file's path in the repository."""
    text = where.replace("\\", "/").removeprefix("file://")
    for prefix in {installed.as_posix().rstrip("/") + "/", installed.resolve().as_posix().rstrip("/") + "/"}:
        if text.startswith(prefix):
            return posixpath.join(folder, text[len(prefix):])
    return text if text.startswith("/") or ":" in text[:3] else posixpath.join(folder, text)
