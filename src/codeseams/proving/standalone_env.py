"""Make a fresh virtual environment outside the working tree and install a package into it with uv, offline."""

from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path

from codeseams.proving.proof_commands import Ran, run_command, tail

TEST_RUNNER = "pytest"
_MISSING = re.compile(r"Because (\S+) was not found in the cache")
_OFFLINE_SIGNS = ("network was disabled", "not found in the cache", "network connectivity is disabled")
_DROPPED = ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "UV_PROJECT_ENVIRONMENT")


class TimedOut(Exception):
    """The step ran past its time limit. The running command was stopped with everything it started."""


class InstallFailed(Exception):
    """The environment could not be made or the package could not be installed. *offline* marks a cache miss."""

    def __init__(self, message: str, offline: bool = False) -> None:
        super().__init__(message)
        self.offline = offline


class Clock:
    """One time limit shared by every command of the step: making the environment, installing and testing."""

    def __init__(self, limit: float) -> None:
        self.limit = limit
        self.started = time.monotonic()

    def seconds(self) -> float:
        """Return the seconds since the step started."""
        return time.monotonic() - self.started

    def run(self, command: list[str], cwd: Path, env: dict[str, str]) -> Ran:
        """Run one command with the time that is left. Running out raises TimedOut."""
        left = self.limit - self.seconds()
        if left <= 0:
            raise TimedOut()
        ran = run_command(command, cwd, left, env=env)
        if ran.code is None and "limit" in ran.problem:
            raise TimedOut()
        return ran


def clean_environment() -> dict[str, str]:
    """Return os.environ without anything that would put the working tree or another environment on the path."""
    environment = {key: value for key, value in os.environ.items() if key not in _DROPPED}
    environment["PYTHONNOUSERSITE"] = "1"
    return environment


def _uv_environment() -> dict[str, str]:
    """Return the environment for uv. It reads only its cache and never downloads a Python."""
    environment = clean_environment()
    environment.update({"UV_OFFLINE": "1", "UV_PYTHON_DOWNLOADS": "never", "UV_NO_PROGRESS": "1"})
    return environment


def env_python(env: Path) -> Path:
    """Return the Python of a virtual environment, on Windows and elsewhere."""
    return env / "Scripts" / "python.exe" if os.name == "nt" else env / "bin" / "python"


def install(scratch: Path, package: Path, python: str, with_runner: bool, clock: Clock) -> Path:
    """Copy the package into *scratch*, make a fresh environment there and install the package, not editable.

    Only the package, its declared dependencies and, when there are tests, the test runner are installed.
    Everything comes from uv's cache or a find-links folder in the developer's uv config. Nothing is downloaded.
    Returns the environment's Python.
    """
    uv = shutil.which("uv")
    if uv is None:
        raise InstallFailed("uv is not installed, so Seams could not install the package on its own. Install uv, "
                            "then run seams apply again.")
    source = scratch / "source"
    shutil.copytree(package, source, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".venv"))
    env = scratch / "env"
    _checked(clock.run([uv, "venv", "--offline", "--quiet", "--python", python, str(env)], scratch,
                       _uv_environment()), "uv venv")
    python_path = env_python(env)
    wanted = [str(source), *([TEST_RUNNER] if with_runner else [])]
    _checked(clock.run([uv, "pip", "install", "--offline", "--quiet", "--python", str(python_path), *wanted],
                       scratch, _uv_environment()), "uv pip install")
    return python_path


def _checked(ran: Ran, name: str) -> None:
    """Raise InstallFailed with uv's own words when a uv command failed. A cache miss is marked offline."""
    if ran.passed:
        return
    said = (ran.stdout + ran.stderr).decode("utf-8", errors="replace")
    if any(sign in said for sign in _OFFLINE_SIGNS):
        missing = sorted(set(_MISSING.findall(said)))
        raise InstallFailed(_offline_text(missing), offline=True)
    raise InstallFailed(f"{name} {ran.outcome()}. {tail(ran)}".rstrip(". ") + ".")


def _offline_text(missing: list[str]) -> str:
    """Say what was not in the cache and how to fill it once with the network on."""
    what = ", ".join(missing) if missing else "a package it needs"
    extras = " ".join(f"--with {name}" for name in sorted({"hatchling", *missing} - {TEST_RUNNER}))
    return (f"uv could not find {what} in its cache, and Seams never downloads during apply. Fill the cache once "
            f"with the network on, for example with uvx {extras} {TEST_RUNNER} --version, then run seams apply "
            "again.")
