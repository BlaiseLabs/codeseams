"""Check a plan, predict its score and show it, for seams plan and seams apply."""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, TextIO

from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError
from codeseams.model_rules import forecast
from codeseams.model_rules.model_groups import CallGroups
from codeseams.models import ModelError
from codeseams.planning.layout import layout, render
from codeseams.planning.plan import definitions_in
from codeseams.planning.plan_check import Module, PlanFileError, check_plan, placement_problems, read_plan
from codeseams.planning.predict import PredictError, predict
from codeseams.planning.predict import render as render_prediction
from codeseams.planning.vague_names import refusals, vague_words
from codeseams.running.asks import name_asks
from codeseams.running.console import print_stop, project_root, stderr_now
from codeseams.scoring.answer_rules import ModelStopped
from codeseams.scoring.question_source import prediction_asks, questions_for
from codeseams.scoring.saved_questions import load_guesses, save_guesses
from codeseams.scoring.score import ScoreError, TooManyUnusable, source_files

if TYPE_CHECKING:
    from codeseams.applying.move_dry_run import DryRun


def prediction_reliable(settings: object, output: TextIO, groups: CallGroups) -> bool:
    """Warn and return False when seams models test marked the guess model config unreliable.

    A config that was never tested, or whose last test passed, is reliable.
    """
    from codeseams.model_commands.models_cli import plan_warning

    warning = plan_warning(project_root(), groups.configs.get("guess", {}), bool(settings.get("purpose_lines", True)))
    if warning is not None:
        print(warning, file=output)
    return warning is None


def passes_own_check(plan: dict[str, object], settings: object, output: TextIO) -> bool:
    """Run the check seams apply runs on a fresh plan, and refuse to write one whose code problems it finds.

    Names are left to the developer. Vague names are reported with a suggestion, and with no model the modules are
    unnamed. Import cycles the code already has are shown as warnings.
    """
    result = check_plan(project_root(), settings, _plan_modules(plan))
    for warning in result.warnings:
        print(warning, file=output)
    for problem in result.move_problems:
        print(f"Warning. {problem} Change it in the plan before seams apply.", file=output)
    problems = result.code_problems()
    if not problems:
        return True
    for problem in problems:
        print(problem, file=output)
    print("Plan error: the plan Seams built fails its own check, so it was not written. This is a bug in Seams.",
          file=output)
    return False


def report_plan(
    plan: dict[str, object], status: str, settings: object, file_name: str, as_json: bool,
    prediction: dict[str, object] | None, reliable: bool, groups: CallGroups,
) -> None:
    """Show the plan next to today's layout, and the predicted score, as text or as JSON alone on stdout."""
    trees = layout(project_root(), settings, plan)
    refused = _plan_refusals(plan, settings)
    if as_json:
        report = {"status": status, "plan_file": file_name, "modules": plan["module"], "layout": trees,
                  "refused_names": refused, "prediction": prediction, "prediction_reliable": reliable,
                  **groups.as_json()}
        print(json.dumps(report, indent=2))
        return
    print(status)
    print("\n".join(render(trees)))
    if prediction is not None:
        print("\n".join(render_prediction(prediction)))
    _print_plan_refusals(refused, file_name)
    print("\n".join(groups.lines()))
    unnamed = any(module["name"].startswith("unnamed_") for module in plan["module"])
    count = len(plan["module"])
    print(f"Wrote {file_name} with {count} module{'s' if count != 1 else ''}."
          + (" Give each unnamed module a name and a purpose before seams apply." if unnamed else ""))


def _plan_modules(plan: dict[str, object]) -> list[Module]:
    """Turn a fresh plan into the modules a check or a prediction reads."""
    return [Module(item["name"], item["purpose"], tuple(item["members"])) for item in plan["module"]]


def _plan_refusals(plan: dict[str, object], settings: object) -> list[str]:
    """Return one line for each vague module name in a fresh plan, with the name build_plan suggested."""
    suggestions = {item["name"]: item["suggested_name"] for item in plan["module"] if "suggested_name" in item}
    return refusals(_plan_modules(plan), vague_words(settings), suggestions)


def fresh_prediction(
    settings: object, plan: dict[str, object], namespace: argparse.Namespace, output: TextIO, groups: CallGroups,
) -> dict[str, object] | None:
    """Predict a fresh plan's score when a model is set or found.

    A model that gives no answer, or more than 20% unusable answers, stops the run. Any other failure leaves the
    prediction out and the plan stands.
    """
    if not groups.has("guess"):
        print("No model is set, so the plan's score is not predicted.", file=output)
        return None
    try:
        return _predict(settings, definitions_in(project_root(), settings), _plan_modules(plan), namespace.seed, True, output,
                        groups, namespace.new_questions)
    except (ModelStopped, TooManyUnusable):
        raise
    except (ModelError, ScoreError, PredictError, ValueError) as error:
        print(f"The plan's score was not predicted. {error}", file=output)
        return None


def _predict(
    settings: object, definitions: list, modules: list[Module], seed: int, save: bool, output: TextIO,
    groups: CallGroups, new: bool = False,
) -> dict[str, object]:
    """Score today's layout and the planned one with the guess model.

    Saved questions and today's saved guesses are reused while they still fit the code. seams plan --score saves nothing.
    """
    guess_model = groups.model("guess")
    include_tests = bool(settings.get("include_tests", False))
    files = source_files(project_root(), include_tests=include_tests)
    questions = questions_for(seed, save, output, groups, new, files)
    memory = load_guesses(project_root())
    prediction = predict(project_root(), definitions, modules, None, guess_model, seed, questions, memory,
                         bool(settings.get("purpose_lines", True)), include_tests)
    if save:
        save_guesses(project_root(), memory)
    return prediction


def before_plan(namespace: argparse.Namespace, settings: object, groups: CallGroups):
    """Return what forecasts a plan once its modules are drawn. It names them, then guesses on both layouts."""

    def before(modules: list) -> None:
        asks = name_asks(modules) if groups.has("plan") and modules else []
        if groups.has("guess"):
            asks += prediction_asks(settings, namespace.seed, namespace.new_questions)
        forecast.before(asks, groups)

    return before


def run_plan_score(
    namespace: argparse.Namespace, settings: object, stderr: TextIO | None, find_groups: Callable[[TextIO], CallGroups],
) -> ExitCode:
    """Predict the score of a hand-edited plan with the guess model. No file is written or moved."""
    output = stderr if stderr is not None else stderr_now()
    path = project_root() / (namespace.plan_file or "seams.plan.toml")
    try:
        modules = read_plan(path)
    except PlanFileError as error:
        print(f"Plan error. {error}", file=output)
        return ExitCode.TOOL_ERROR
    skipped: dict[str, int] = {}
    definitions = definitions_in(project_root(), settings, skipped)
    problems = placement_problems(definitions, modules, skipped)
    if problems:
        print("\n".join(problems))
        print("The plan cannot be scored until it places every definition exactly once.")
        return ExitCode.PROBLEMS_FOUND
    groups = find_groups(output)
    if not groups.has("guess"):
        print("seams plan --score needs a model. Set one in [tool.seams.model], or start Ollama or LM Studio.",
              file=output)
        return ExitCode.TOOL_ERROR
    try:
        forecast.before(prediction_asks(settings, namespace.seed), groups)
        prediction = _predict(settings, definitions, modules, namespace.seed, False, output, groups)
    except (ModelError, ScoreError, PredictError, ValueError) as error:
        print_stop("Prediction error. ", error, groups, output)
        return ExitCode.TOOL_ERROR
    reliable = prediction_reliable(settings, output, groups)
    if namespace.as_json:
        print(json.dumps({"plan_file": path.name, "prediction": prediction, "prediction_reliable": reliable,
                          **groups.as_json()}, indent=2))
    else:
        print("\n".join(render_prediction(prediction)))
        print("\n".join(groups.lines()))
    return ExitCode.CLEAN


def _print_plan_refusals(refused: list[str], file_name: str) -> None:
    """Mark each vague name the model proposed as refused, so the developer renames it before apply."""
    for line in refused:
        print(line)
    if refused:
        count = len(refused)
        print(f"{count} module name{'s are' if count != 1 else ' is'} refused. Rename "
              f"{'them' if count != 1 else 'it'} in {file_name} before seams apply.")


def run_plan_check(
    namespace: argparse.Namespace, settings: object, stderr: TextIO | None, seconds: float, every_move: bool = False,
) -> ExitCode:
    """Check a hand-edited plan against the code. Problems go to stdout, warnings and errors to stderr.

    Each module's move is tried on a scratch copy, so every blocker seams apply would stop at is listed. No trial
    starts after *seconds* unless *every_move* or --all-moves is set, as seams apply sets it.
    """
    output = stderr if stderr is not None else stderr_now()
    path = project_root() / (namespace.plan_file or "seams.plan.toml")
    started = time.monotonic()
    try:
        modules = read_plan(path)
        result = check_plan(project_root(), settings, modules)
        limit = None if every_move or getattr(namespace, "all_moves", False) else started + seconds
        dry_run = _move_blockers(settings, modules, result.unsure_modules, limit,
                                 getattr(namespace, "move_published_entry_points", False))
    except PlanFileError as error:
        print(f"Plan error. {error}", file=output)
        return ExitCode.TOOL_ERROR
    except HelperError as error:
        print(error, file=output)
        return ExitCode.TOOL_ERROR
    for warning in result.warnings:
        print(warning, file=output)
    if result.allowed_vague:
        print(f"Allowed vague names are {', '.join(result.allowed_vague)}.", file=output)
    blockers = dry_run.lines()
    if result.problems or blockers:
        for problem in [*result.problems, *blockers]:
            print(problem)
        count = len(result.problems) + len(blockers)
        print(f"The plan is not valid. It has {count} problem{'s' if count != 1 else ''}.")
        _print_untried(dry_run, seconds)
        return ExitCode.PROBLEMS_FOUND
    print(f"The plan is valid. It places all {result.definitions} definitions once in {result.modules} modules "
          "and adds no import cycle.")
    _print_untried(dry_run, seconds)
    return ExitCode.CLEAN


def _print_untried(dry_run: DryRun, seconds: float) -> None:
    """Say how many module moves the time limit left untried and how to try them all."""
    if dry_run.tried < dry_run.total:
        print(f"Seams tried the moves of {dry_run.tried} of {dry_run.total} modules within the "
              f"{seconds:g}-second limit. seams apply tries all of them before it changes anything, and "
              "seams plan --check --all-moves tries them all now.")


def _move_blockers(settings: object, modules: list[Module], unsure: set[str], limit: float | None,
                   move_published: bool = False) -> DryRun:
    """Try the moves on a scratch copy, none starting after *limit*, and return what would stop seams apply.

    Modules with a plan problem are left out, since their moves are not settled yet.
    """
    from codeseams.applying.move_dry_run import find_blockers

    checked = frozenset(settings.get("runtime_imports_checked", []) if hasattr(settings, "get") else [])
    return find_blockers(project_root(), modules, frozenset(unsure), checked, limit, move_published)
