"""Write the run's log to stderr or a file at the chosen level, with every key hidden before a line is written."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TextIO

from codeseams.model_rules import key_guard

LEVELS = {"error": logging.ERROR, "warning": logging.WARNING, "info": logging.INFO, "debug": logging.DEBUG}
LEVEL_VARIABLE = "SEAMS_LOG"
LOG = logging.getLogger("codeseams")


class LogSettingError(ValueError):
    """The log level or log file cannot be used."""


class _HidingFormatter(logging.Formatter):
    """Format a record, traceback included, then hide every key in the finished text."""

    def format(self, record: logging.LogRecord) -> str:
        return key_guard.scrub(super().format(record))


def chosen_level(flag: str | None) -> str | None:
    """Return the level from --log-level, else from SEAMS_LOG, else None for no log."""
    level = flag or os.environ.get(LEVEL_VARIABLE, "").strip().lower() or None
    if level is not None and level not in LEVELS:
        raise LogSettingError(f"The log level must be one of {', '.join(LEVELS)}. {LEVEL_VARIABLE} or --log-level "
                              "holds something else.")
    return level


@contextmanager
def logging_to(level: str | None, log_file: str | None, stream: TextIO) -> Iterator[None]:
    """Send the codeseams log to *stream*, and to *log_file* when one is given, for the length of a run.

    With neither a level nor a file nothing is logged. A file with no level gets the info level.
    """
    handlers: list[logging.Handler] = []
    if level is not None:
        handlers.append(logging.StreamHandler(stream))
    if log_file is not None:
        try:
            handlers.append(logging.FileHandler(Path(log_file), encoding="utf-8"))
        except OSError as error:
            raise LogSettingError(f"Could not open the log file {log_file}. {error.strerror or error}") from error
    formatter = _HidingFormatter("seams %(levelname)s %(message)s")
    for handler in handlers:
        handler.setFormatter(formatter)
        LOG.addHandler(handler)
    previous = LOG.level, LOG.propagate
    LOG.setLevel(LEVELS[level or "info"] if handlers else logging.CRITICAL + 1)
    LOG.propagate = False
    try:
        yield
    finally:
        for handler in handlers:
            LOG.removeHandler(handler)
            handler.close()
        LOG.setLevel(previous[0])
        LOG.propagate = previous[1]
