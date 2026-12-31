"""Find the Python, JavaScript and TypeScript files Seams scans, leaving out tests, vendored and ignored code."""

from __future__ import annotations

import fnmatch
import os
import subprocess
from collections.abc import Iterable
from pathlib import Path

from codeseams.model_rules.runtime import readable

PYTHON_SUFFIXES = (".py",)
JS_SUFFIXES = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx")
SOURCE_SUFFIXES = PYTHON_SUFFIXES + JS_SUFFIXES
_SKIPPED_DIRECTORIES = frozenset(
    {
        ".git",
        ".nox",
        ".tox",
        ".venv",
        ".virtualenv",
        "venv",
        "virtualenv",
        "env",
        "build",
        "dist",
        "node_modules",
        "bower_components",
        ".next",
        ".nuxt",
        ".svelte-kit",
        "site-packages",
        "vendor",
        "vendors",
        "vendored",
        "_vendor",
        "third_party",
    }
)
_JS_TEST_DIRECTORIES = frozenset({"__tests__", "__mocks__"})
_JS_TEST_MARKS = (".test.", ".spec.")


def is_js(path: Path | str) -> bool:
    """Say whether a path is a JavaScript or TypeScript source file."""
    return Path(path).suffix in JS_SUFFIXES


def source_paths(root: Path, settings: object, suffixes: tuple[str, ...] = SOURCE_SUFFIXES) -> list[Path]:
    """Return the included source files with the given suffixes, in path order.

    The npm build leaves out Python files when the machine has no Python, saying so once a run.
    """
    candidates = [path for path in _walk(root, suffixes) if not _left_out(root, path, settings)]
    ignored = _git_ignored(root, candidates)
    return readable([path for path in candidates if path.relative_to(root).as_posix() not in ignored])


def python_paths(root: Path, settings: object) -> list[Path]:
    """Return the included Python files, in path order."""
    return source_paths(root, settings, PYTHON_SUFFIXES)


def every_code_path(root: Path) -> list[Path]:
    """Return every Python, JS and TS file, tests and excluded files too, outside skipped folders and environments."""
    return list(_walk(root, SOURCE_SUFFIXES))


def _walk(root: Path, suffixes: tuple[str, ...]) -> Iterable[Path]:
    """Walk the tree once, never entering skipped folders or virtual environments."""
    found = []
    for directory, folders, files in os.walk(root):
        here = Path(directory)
        folders[:] = [name for name in folders if name not in _SKIPPED_DIRECTORIES and not _is_environment(here / name)]
        found.extend(here / name for name in files if name.endswith(suffixes))
    return sorted(found)


def _is_environment(directory: Path) -> bool:
    """Say whether a folder is a Python virtual environment."""
    return (directory / "pyvenv.cfg").is_file()


def _left_out(root: Path, path: Path, settings: object) -> bool:
    """Say whether settings or naming rules leave a file out of the scan."""
    relative = path.relative_to(root)
    if _is_virtual_environment(root, path) or is_minified_name(relative.name):
        return True
    if not settings.get("include_tests") and is_test_path(relative):
        return True
    return _matches_exclude(relative, settings.get("exclude"))


def is_minified_name(name: str) -> bool:
    """Say whether a JS file name marks it as minified, like `app.min.js`."""
    return is_js(name) and ".min." in name


def is_test_path(path: Path) -> bool:
    """Say whether a path follows a common test-file naming rule for its language."""
    if any(part in {"test", "tests"} for part in path.parts):
        return True
    if path.name.startswith("test_") or path.name.endswith("_test.py"):
        return True
    if not is_js(path):
        return False
    return any(part in _JS_TEST_DIRECTORIES for part in path.parts) or any(mark in path.name for mark in _JS_TEST_MARKS)


def _is_virtual_environment(root: Path, path: Path) -> bool:
    """Return whether *path* sits in a virtual environment directory."""
    directory = path.parent
    while True:
        if _is_environment(directory):
            return True
        if directory == root:
            return False
        directory = directory.parent


def _git_ignored(root: Path, paths: Iterable[Path] | None = None) -> set[str]:
    """Return the given paths (all Python files when none are given) that Git ignores, if this is a work tree."""
    chosen = root.rglob("*.py") if paths is None else paths
    listed = [path.relative_to(root).as_posix().encode() + b"\0" for path in chosen]
    if not listed:
        return set()
    try:
        completed = subprocess.run(
            ["git", "check-ignore", "-z", "--stdin"],
            cwd=root,
            input=b"".join(listed),
            capture_output=True,
            check=False,
        )
    except OSError:
        return set()
    return {item.decode() for item in completed.stdout.split(b"\0") if item}


def _matches_exclude(path: Path, patterns: object) -> bool:
    """Match Git-like configured glob patterns against a relative path."""
    name = path.as_posix()
    return any(fnmatch.fnmatch(name, pattern) or path.match(pattern) for pattern in patterns)


def physical_line_count(text: str) -> int:
    """Count physical lines, blanks and comments included, without treating form-feed as a line boundary."""
    if not text:
        return 0
    return text.count("\n") + (not text.endswith("\n"))
