"""Exit codes shared by every Seams command."""

from enum import IntEnum


class ExitCode(IntEnum):
    """The stable exit codes returned by Seams."""

    CLEAN = 0
    PROBLEMS_FOUND = 1
    TOOL_ERROR = 2
    STOPPED_AT_CAP = 3


CLEAN = ExitCode.CLEAN
PROBLEMS_FOUND = ExitCode.PROBLEMS_FOUND
TOOL_ERROR = ExitCode.TOOL_ERROR
STOPPED_AT_CAP = ExitCode.STOPPED_AT_CAP

