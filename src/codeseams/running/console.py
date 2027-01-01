"""Say where a command runs, where its errors go and why it stopped."""

from __future__ import annotations

import sys
from typing import TextIO

from codeseams.model_rules.model_groups import CallGroups


def stderr_now() -> TextIO:
    return sys.stderr


def project_root():
    """Get the project directory only when a structure scan needs it."""
    from pathlib import Path

    return Path.cwd()


def print_stop(prefix: str, error: Exception, groups: CallGroups, output: TextIO) -> None:
    """Say why a run stopped and the calls it made, retries included, in one line, then any unusable answers."""
    reason = str(error).rstrip(".")
    calls = f" {groups.lines()[0]}" if groups.total().calls else ""
    print(f"{prefix}{reason}.{calls}", file=output)
    for item in getattr(error, "unusable", []):
        print(f"  Unusable {item['id']}. {item['error']}", file=output)
