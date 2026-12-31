"""Start the Node helper only when JS or TS files need it, and talk to it with JSON over stdin and stdout."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import codeseams

HELPER_TIMEOUT_SECONDS = 600
_HELPER_FILE = "helper.mjs"


class HelperError(Exception):
    """The Node helper is missing, failed or gave an answer Seams cannot read."""


class NodeMissing(HelperError):
    """No Node could be found to run the helper."""


def find_node() -> str:
    """Return the Node to run, from `SEAMS_NODE`, the PATH or `~/.local/bin/node`."""
    configured = os.environ.get("SEAMS_NODE")
    if configured:
        return configured
    found = shutil.which("node")
    if found:
        return found
    local = Path.home() / ".local" / "bin" / "node"
    if local.is_file():
        return str(local)
    raise NodeMissing(
        "This project has JavaScript or TypeScript files, and reading them needs Node 18 or newer. "
        "Install Node, or set SEAMS_NODE to its path."
    )


def helper_script() -> Path:
    """Return the helper's entry file, from `SEAMS_JS_HELPER`, the installed package or the source tree's `js` folder."""
    configured = os.environ.get("SEAMS_JS_HELPER")
    places = [Path(configured)] if configured else [folder / "js" / _HELPER_FILE for folder in _above()]
    script = next((place for place in places if place.is_file()), None)
    if script is None:
        raise HelperError(f"The JavaScript helper is missing. Seams looked for it at {places[0]}.")
    return script


def _above() -> list[Path]:
    """Return the folders Seams is installed in, then those above them, up to the project's top in a source tree."""
    installed = [Path(place).resolve() for place in codeseams.__path__]
    return [*installed, *(parent for place in installed for parent in list(place.parents)[:5])]


def run_helper(command: str, payload: dict[str, object]) -> dict[str, object]:
    """Send one request to the helper and return its JSON answer."""
    request = json.dumps({"command": command, **payload})
    try:
        completed = subprocess.run(
            [find_node(), str(helper_script())],
            input=request,
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=HELPER_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise HelperError(f"The JavaScript helper could not run: {error}") from error
    return _answer(completed)


def _answer(completed: subprocess.CompletedProcess[str]) -> dict[str, object]:
    """Read the helper's answer, turning any failure into one plain message."""
    try:
        answer = json.loads(completed.stdout)
    except json.JSONDecodeError:
        answer = None
    if completed.returncode != 0 or not isinstance(answer, dict) or "error" in answer:
        detail = answer.get("error") if isinstance(answer, dict) else (completed.stderr.strip() or completed.stdout)
        raise HelperError(f"The JavaScript helper failed: {str(detail)[:500]}")
    return answer
