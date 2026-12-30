"""Say which language runtimes this copy of Seams can use, so each install needs only the language it reads."""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

PYTHON_HINT = "Reading them needs Python 3.10 or later. Install Python, or set SEAMS_PYTHON to its path."
PLUGIN_HINT = ("The npm install of Seams runs on Node alone and cannot load Python plugins. "
               "Install Seams with pip or uv to use it.")
_LIBRARY_PATHS = ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "LIBPATH")
_warned: set[str] = set()


class PythonMissing(Exception):
    """The npm install found no Python to run a project's Python code with."""


def frozen() -> bool:
    """Say whether this is the self-contained build the npm package carries, with the Python core packed inside."""
    return bool(getattr(sys, "frozen", False))


def find_python() -> str:
    """Return the Python that runs a project's own Python code, such as its tests.

    The Python install uses the Python it runs on. The npm build looks at `SEAMS_PYTHON`, then the PATH, and starts
    nothing to find it.
    """
    if not frozen():
        return sys.executable
    configured = os.environ.get("SEAMS_PYTHON")
    if configured:
        return configured
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found and "WindowsApps" not in Path(found).parts:  # Windows ships a python that only opens the store.
            return found
    raise PythonMissing(f"This project has Python files. {PYTHON_HINT}")


def python_or_empty() -> str:
    """Return the Python that runs a project's code, or an empty string when the npm build found none."""
    try:
        return find_python()
    except PythonMissing:
        return ""


def readable(paths: list[Path], warn: Callable[[str], None] | None = None) -> list[Path]:
    """Drop the Python files when no Python can read them, saying once a run how many were left out."""
    if not frozen() or python_or_empty():
        return paths
    kept = [path for path in paths if path.suffix != ".py"]
    left_out = len(paths) - len(kept)
    if left_out and "python" not in _warned:
        _warned.add("python")
        (warn or _to_stderr)(f"Left out {left_out} Python files. {PYTHON_HINT}")
    return kept


def _to_stderr(message: str) -> None:
    """Print a warning on stderr."""
    print(message, file=sys.stderr)


def restore_library_path() -> None:
    """Give the programs the npm build starts, such as Node and git, the library path the user had.

    The packed build points the library path at its own folder while it starts. Node or git must not load those
    libraries.
    """
    if not frozen():
        return
    for name in _LIBRARY_PATHS:
        original = os.environ.pop(f"{name}_ORIG", None)
        if original is not None:
            os.environ[name] = original
        else:
            os.environ.pop(name, None)
