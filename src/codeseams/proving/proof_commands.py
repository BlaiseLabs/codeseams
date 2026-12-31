"""Run the developer's proof commands with a time limit and say where their output differs."""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Ran:
    """One finished command. The exit code is None when it could not start or ran out of time."""

    command: str
    code: int | None
    stdout: bytes
    stderr: bytes
    seconds: float
    problem: str = ""

    @property
    def passed(self) -> bool:
        """Say whether the command ran to the end and exited 0."""
        return self.code == 0

    def outcome(self) -> str:
        """Say in a few words how the command ended."""
        return self.problem or f"exited {self.code}"


def describe(command: str | list[str]) -> str:
    """Return a command as the developer would type it."""
    return command if isinstance(command, str) else shlex.join(command)


def run_command(command: str | list[str], cwd: Path, timeout: float, stdin: bytes | None = None,
                env: dict[str, str] | None = None) -> Ran:
    """Run one command in *cwd*. A string goes through the shell, a list runs as it is.

    A command that runs past *timeout* seconds is stopped with everything it started.
    """
    started = time.monotonic()
    try:
        process = subprocess.Popen(command, shell=isinstance(command, str), cwd=cwd, env=env,
                                   stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_own_group())
    except OSError as error:
        return Ran(describe(command), None, b"", b"", 0.0, f"could not start ({error.strerror or error})")
    try:
        stdout, stderr = process.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop(process)
        stdout, stderr = process.communicate()
        return Ran(describe(command), None, stdout, stderr, time.monotonic() - started,
                   f"ran past the {timeout:g} second limit and was stopped")
    except BaseException:
        _stop(process)
        process.wait()
        raise
    return Ran(describe(command), process.returncode, stdout, stderr, time.monotonic() - started)


def _own_group() -> dict[str, object]:
    """Start the command in its own process group, so a time-out stops its children too."""
    if os.name == "nt":  # pragma: no cover - Windows only
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _stop(process: subprocess.Popen) -> None:
    """Stop a command and every process it started."""
    try:
        if os.name == "nt":  # pragma: no cover - Windows only
            process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def first_difference(before: bytes, after: bytes) -> int | None:
    """Return the offset of the first byte that differs, or None when the two are the same."""
    if before == after:
        return None
    for offset, (left, right) in enumerate(zip(before, after)):
        if left != right:
            return offset
    return min(len(before), len(after))


def compare_output(before: Ran, after: Ran) -> str:
    """Return an empty string when stdout and exit code match byte for byte, else what differs."""
    if before.problem or after.problem:
        return f"{before.command} {before.outcome()} before and {after.outcome()} after"
    problems = []
    if before.code != after.code:
        problems.append(f"exit code {before.code} before and {after.code} after")
    offset = first_difference(before.stdout, after.stdout)
    if offset is not None:
        problems.append(f"stdout differs at byte {offset}, {_excerpt(before.stdout, offset)} before and "
                        f"{_excerpt(after.stdout, offset)} after")
    return f"{before.command} gave {' and '.join(problems)}" if problems else ""


def _excerpt(data: bytes, offset: int) -> str:
    """Show up to 24 bytes from the offset, so the reader sees where the outputs part."""
    piece = data[offset:offset + 24]
    return repr(piece) if piece else "the end of the output"


def tail(ran: Ran, lines: int = 5) -> str:
    """Return the last lines a command printed, joined for one evidence line."""
    text = (ran.stdout + ran.stderr).decode("utf-8", errors="replace").strip().splitlines()
    return " | ".join(line.strip() for line in text[-lines:] if line.strip())
