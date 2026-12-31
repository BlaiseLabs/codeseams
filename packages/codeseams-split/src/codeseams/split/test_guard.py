"""Test guard: a refactor must pass the project's ORIGINAL tests, unchanged (2026-12-29).

    python3 testguard.py REPO BASE_REF -- TEST COMMAND...

1. Every test file, conftest.py and test setting (pytest/tox/setup.cfg/pyproject sections) at BASE_REF is compared with
   the working tree. Any change, addition or removal is listed with its diff, so nobody can quietly edit a test to make
   a refactor pass.
2. The tests and test settings from BASE_REF are put back into a scratch copy of the working tree, and the test command
   runs there. So even if a test was changed, the refactor is judged by the tests as they were.

3. If the command mentions $JUNIT (as in `pytest --junitxml=$JUNIT`), the original tests also run on the ORIGINAL code
   in the same way, and the two runs are compared test by test. Some projects have tests that can't pass here (no
   network, no browser, no key). Those are counted openly, and every test that passed before must still pass.

Exit 0 only when no test file changed and the original tests pass, or do as well as they did before (3). Writes REPO/.seams/testguard.json.
"""
from __future__ import annotations

import fnmatch
import re
import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path

TEST_GLOBS = ["tests/*", "test/*", "testing/*", "*/tests/*", "*/test/*", "test_*.py", "*/test_*.py", "*_test.py",
              "*/*_test.py", "conftest.py", "*/conftest.py", "pytest.ini", "tox.ini", "noxfile.py", ".coveragerc",
              "*.test.*", "*.spec.*", "__tests__/*", "*/__tests__/*", "*vitest.config.*", "*jest.config.*",
              "*playwright.config.*", "*vitest.setup.*", "*jest.setup.*", "package.json", "*/package.json"]
SETTING_FILES = {"pyproject.toml": r"^\[tool\.(pytest|coverage)[^\]]*\]", "setup.cfg": r"^\[(tool:pytest|coverage:[^\]]*)\]"}


def git(repo: Path, *a: str) -> str:
    return subprocess.run(["git", *a], cwd=repo, capture_output=True, text=True, check=True).stdout


def text_of(b: bytes) -> str:
    """Any file as text and back again without losing a byte (test folders hold images and broken files too)."""
    return b.decode("utf-8", "surrogateescape")


def show(repo: Path, ref: str, path: str) -> str:
    return text_of(subprocess.run(["git", "show", f"{ref}:{path}"], cwd=repo, capture_output=True, check=True).stdout)


def is_test(path: str) -> bool:
    return any(fnmatch.fnmatch(path, g) for g in TEST_GLOBS)


def section(text: str, head: str) -> str:
    """The test-setting sections of a config file, so only those are compared."""
    out, keep = [], False
    for ln in text.splitlines():
        if ln.startswith("["):
            keep = bool(re.match(head, ln))
        if keep:
            out.append(ln)
    return "\n".join(out)


def _settings(path: str, text: str) -> tuple[str, str] | None:
    """Return the test settings a config file holds, under a name of their own, or None for any other file."""
    head = SETTING_FILES.get(path.rsplit("/", 1)[-1])
    return (f"{path} (test settings)", section(text, head)) if head else None


def _snapshot(paths: list[str], read: Callable[[str], str]) -> dict[str, str]:
    snap = {}
    for path in paths:
        if is_test(path):
            snap[path] = read(path)
        elif path.rsplit("/", 1)[-1] in SETTING_FILES:
            name, text = _settings(path, read(path))
            snap[name] = text
    return snap


def snapshot_base(repo: Path, base: str) -> dict[str, str]:
    """Read every test file and test setting as it was at *base*, for the whole repository."""
    listed = git(repo, "ls-tree", "-r", "-z", "--name-only", base).split("\0")
    return _snapshot([path for path in listed if path], lambda path: show(repo, base, path))


def snapshot_now(repo: Path, untracked: bool) -> dict[str, str]:
    """Read every test file and test setting as it is now, files git doesn't track yet too when *untracked* is set."""
    more = ["--others", "--exclude-standard"] if untracked else []
    listed = git(repo, "ls-files", "-z", "--cached", *more).split("\0")
    paths = [path for path in dict.fromkeys(listed) if path and (repo / path).is_file()]
    return _snapshot(paths, lambda path: text_of((repo / path).read_bytes()))


def diff_text(a: str, b: str, name: str) -> str:
    import difflib
    return "".join(difflib.unified_diff(a.splitlines(True), b.splitlines(True), f"before/{name}", f"after/{name}", n=2))


def outcomes(xml: Path) -> dict[str, str]:
    """test name -> passed, failed or skipped, from a pytest report"""
    if not xml.exists():
        return {}
    out = {}
    for c in ET.parse(xml).getroot().iter("testcase"):
        kinds = {k.tag for k in c}
        out[f"{c.get('classname')}::{c.get('name')}"] = "failed" if kinds & {"failure", "error"} else \
            "skipped" if "skipped" in kinds else "passed"
    return out


def changed_tests(repo: Path, base: str, untracked: bool = True) -> list[dict]:
    """List every test file and test setting that differs from *base*, each with its diff. A refactor changes none.

    With *untracked* off, files git doesn't track are left out, such as the caches a test run writes next to the tests.
    """
    repo = Path(git(repo, "rev-parse", "--show-toplevel").strip())  # a package in a bigger repository has tests all over it
    before, after = snapshot_base(repo, base), snapshot_now(repo, untracked)
    changes = []
    for path in sorted(set(before) | set(after)):
        old, new = before.get(path), after.get(path)
        if old != new:
            kind = "added" if old is None else "removed" if new is None else "changed"
            changes.append({"file": path, "kind": kind, "diff": diff_text(old or "", new or "", path)[:4000]})
    return changes
