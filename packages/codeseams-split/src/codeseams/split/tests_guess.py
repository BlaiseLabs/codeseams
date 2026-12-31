"""Work out how a project runs its tests, so a first split needs no settings file."""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path

_LOCKS = (("pnpm-lock.yaml", "pnpm test"), ("yarn.lock", "yarn test"), ("bun.lock", "bun run test"), ("bun.lockb", "bun run test"))


def guess_tests(root: Path, script: bool) -> str:
    """Return the project's likely test command for JS and TS files or for Python ones, or an empty string."""
    return _script_tests(root) if script else _python_tests(root)


def _script_tests(root: Path) -> str:
    try:
        scripts = json.loads((root / "package.json").read_text(encoding="utf-8")).get("scripts", {})
        test = scripts.get("test", "")
    except (OSError, ValueError, AttributeError):
        return ""
    if not isinstance(test, str) or not test or "no test specified" in test:
        return ""
    return next((command for lock, command in _LOCKS if (root / lock).exists()), "npm test")


def _python_tests(root: Path) -> str:
    named = [root / name for name in ("pyproject.toml", "setup.cfg", "tox.ini", "pytest.ini", "requirements-dev.txt")]
    mentioned = any(path.is_file() and "pytest" in path.read_text(encoding="utf-8", errors="replace") for path in named)
    if not mentioned and not any(root.glob("tests/**/test_*.py")) and not any(root.glob("test/**/test_*.py")):
        return ""
    return f"{shlex.quote(project_python(root) or 'python')} -m pytest -q"


def project_python(root: Path) -> str:
    """Return the Python of the project's own virtual environment, or an empty string when it has none."""
    inside = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    found = (root / name / inside[0] / inside[1] for name in (".venv", "venv"))
    return next((str(path) for path in found if path.is_file()), "")
