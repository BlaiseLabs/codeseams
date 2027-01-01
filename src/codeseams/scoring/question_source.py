"""Reuse the saved questions for a score, or have the plan model write new ones."""

from __future__ import annotations

import argparse
from typing import TextIO

from codeseams.model_rules import forecast
from codeseams.model_rules.model_groups import CallGroups
from codeseams.running.asks import guess_asks, score_asks
from codeseams.running.console import project_root
from codeseams.scoring.saved_questions import (
    QUESTIONS_FILE,
    load_questions,
    questions_model,
    save_questions,
    saved_in_tests,
)
from codeseams.scoring.score import mark_split, scored_before, source_files, without_purposes, write_questions


def before_score(namespace: argparse.Namespace, groups: CallGroups, memory: dict | None, batch: int, planning: bool):
    """Return what forecasts a score once its files are read. A score whose guesses are all saved makes no call."""

    def before(files: list, shown: list) -> None:
        saved = None if namespace.new_questions else load_questions(project_root(), files, namespace.seed)
        known = saved is not None and scored_before(memory, groups.model("guess"), shown, saved, namespace.seed, planning)
        forecast.before([] if known else score_asks(files, shown, saved, namespace.seed, batch, planning), groups)

    return before


def prediction_asks(settings: object, seed: int, new: bool = False) -> list:
    """List the guesses on today's layout and on the planned one, whose file list is about as long."""
    files = source_files(project_root(), include_tests=bool(settings.get("include_tests", False)))
    shown = files if settings.get("purpose_lines", True) else without_purposes(files)
    asks = score_asks(files, shown, None if new else load_questions(project_root(), files, seed), seed, 1, False)
    return asks + guess_asks(shown, sum(ask.group == "guess" for ask in asks))


def saved_or_new(seed: int, new: bool, output: TextIO, groups: CallGroups):
    """Return the question source of seams score and seams baseline. It reuses or writes the questions, and saves."""
    return lambda files: questions_for(seed, True, output, groups, new, files)


def questions_for(
    seed: int, save: bool, output: TextIO, groups: CallGroups, new: bool = False, files: list | None = None,
) -> list[dict[str, object]]:
    """Reuse the saved questions and their split, or have the plan model write them and save them when asked to.

    With *new* the saved questions are ignored and written again.
    """
    root = project_root()
    files = list(source_files(root)) if files is None else files
    saved = None if new else load_questions(root, files, seed)
    if saved is not None:
        groups.made_earlier("plan", questions_model(root), QUESTIONS_FILE.as_posix())
        return saved
    in_tests = 0 if new else saved_in_tests(root, files)
    if in_tests:
        print(f"{in_tests} saved question{'s point' if in_tests != 1 else ' points'} at test files, which the score "
              "leaves out unless include_tests = true, so the plan model writes the questions again.", file=output)
    questions = write_questions(files, groups.model("plan"), seed)
    if save:
        save_questions(root, questions, seed, [groups.entry("plan")])
        return mark_split(questions, seed)
    print(f"No saved questions fit this code, so the plan model wrote them for this run. seams plan and seams score "
          f"save them in {QUESTIONS_FILE.as_posix()}, and later runs then call only the guess model.", file=output)
    return questions
