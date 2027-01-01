"""Provide the command-line interface for Seams."""

from __future__ import annotations

import argparse
import contextlib
import sys
import time
from collections.abc import Sequence
from typing import TextIO

from codeseams import __version__
from codeseams.cli_options import build_parser
from codeseams.cli_options import split_arguments as _split_arguments
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError
from codeseams.model_commands.local_model import NO_MODEL_HINT, find_local_model
from codeseams.model_rules import forecast, key_guard
from codeseams.model_rules.key_guard import HiddenKeys
from codeseams.model_rules.model_groups import CallGroups, group_configs
from codeseams.model_rules.settings import SettingsError, load_settings
from codeseams.models import MissingKey, ModelError
from codeseams.models import load as load_model
from codeseams.planning.plan import PlanError, build_plan, write_plan
from codeseams.planning.plan_cli import (
    before_plan,
    fresh_prediction,
    passes_own_check,
    prediction_reliable,
    report_plan,
    run_plan_check,
    run_plan_score,
)
from codeseams.running import held, usage_report
from codeseams.running.console import print_stop, project_root, stderr_now
from codeseams.running.run_log import LOG, LogSettingError, chosen_level, logging_to
from codeseams.scoring.answer_rules import ModelStopped
from codeseams.scoring.question_source import before_score, saved_or_new
from codeseams.scoring.saved_questions import load_guesses, save_guesses
from codeseams.scoring.score import ScoreError, TooManyUnusable, score_project
from codeseams.scoring.score_cli import finish_score, guess_batch_size, run_facts
from codeseams.scoring.score_text import print_score as _print_score  # noqa: F401 - still read from here by its old name.
from codeseams.scoring.structure import collect_facts

MOVE_SECONDS = 7.0
"""seams plan --check starts no module's trial move after this many seconds, so the check stays under 10."""


def run(arguments: Sequence[str] | None = None, stderr: TextIO | None = None) -> ExitCode:
    """Run Seams and return its single defined exit code.

    Everything the run prints, logs or raises goes through streams that hide each model key it knows.
    """
    with contextlib.redirect_stdout(HiddenKeys(sys.stdout)), contextlib.redirect_stderr(HiddenKeys(sys.stderr)):
        errors = HiddenKeys(stderr) if stderr is not None else None
        try:
            return _run_logged(arguments, errors)
        except Exception as error:  # noqa: BLE001 - an unexpected error still exits 2, with every key hidden.
            return _internal_error(error, errors)


def _internal_error(error: Exception, stderr: TextIO | None) -> ExitCode:
    """Say in one line that Seams hit a bug, log the traceback, and exit 2. Both go through the key hiding."""
    LOG.debug("Seams stopped on an unexpected error", exc_info=error)
    message = key_guard.scrub(f"{type(error).__name__}. {error}")
    print(f"Internal error: {message}. This is a bug in Seams. Run again with --log-level debug to see where it "
          "happened.", file=stderr if stderr is not None else stderr_now())
    return ExitCode.TOOL_ERROR


def _run_logged(arguments: Sequence[str] | None, stderr: TextIO | None) -> ExitCode:
    """Parse the command line, start the log it asks for, and run the command."""
    parser = build_parser()
    try:
        namespace = parser.parse_args(_split_arguments(arguments))
    except SystemExit as error:
        return ExitCode(error.code)
    output = stderr if stderr is not None else stderr_now()
    try:
        level = chosen_level(getattr(namespace, "log_level", None))
        with logging_to(level, getattr(namespace, "log_file", None), output):
            LOG.info("seams %s %s", __version__, namespace.command or "")
            try:
                return _run_command(parser, namespace, stderr)
            except Exception as error:  # noqa: BLE001 - logged here, while the log is still open.
                return _internal_error(error, stderr)
    except LogSettingError as error:
        print(f"Log error: {error}", file=output)
        return ExitCode.TOOL_ERROR


def _run_command(parser: argparse.ArgumentParser, namespace: argparse.Namespace, stderr: TextIO | None) -> ExitCode:
    """Load the settings, hide the keys they name, and run the command."""
    if namespace.command is None:
        parser.print_help()
        return ExitCode.CLEAN
    if namespace.command == "undo":  # Undo needs no settings, so a broken settings file never blocks it.
        from codeseams.applying.undo import run_undo

        return run_undo(project_root(), namespace.as_json, stderr if stderr is not None else stderr_now())
    try:
        settings = load_settings()
    except SettingsError as error:
        output = stderr if stderr is not None else stderr_now()
        print(f"Settings error: {key_guard.hide_key_shapes(str(error))}", file=output)
        return ExitCode.TOOL_ERROR
    if settings is not None:  # Embedders may stand in for the settings with None.
        key_guard.remember_variables(key_guard.key_variables(settings))
        LOG.debug("Settings from %s: %s", settings.source or "defaults", key_guard.mask_config(dict(settings.values)))
    return _dispatch_capped(namespace, settings, stderr)


def _dispatch_capped(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Run the command held to its cost cap and token limits. A stop exits 3, and a limit that cannot hold exits 2."""
    return held.run_held(lambda: _dispatch(namespace, settings, stderr), namespace, settings, project_root(), sys.stdout,
                         stderr if stderr is not None else stderr_now())


def _dispatch(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Run the command that needs settings."""
    runners = {
        "score": _run_score_or_facts, "plan": _run_plan, "apply": _run_apply, "packages": _run_packages,
        "check": _run_check, "baseline": _run_baseline, "mcp": _run_mcp, "usage": _run_usage, "models": _run_models,
        "untangle": _run_untangle, "split": _run_split, "folders": _run_reader, "explain": _run_reader,
    }
    return runners[namespace.command](namespace, settings, stderr)


def _run_score_or_facts(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Run seams score, or only the part of it that needs no model."""
    if namespace.facts:
        return run_facts(namespace, settings, stderr)
    if settings is None:  # Compatibility for embedders that have not supplied settings yet.
        print("seams score is not built yet.")
        return ExitCode.TOOL_ERROR
    return _run_score(namespace, settings, stderr)


def _run_mcp(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Answer an agent's questions over standard input and output."""
    from codeseams.scoring.baseline_cli import run_mcp

    output = stderr if stderr is not None else stderr_now()
    gate = {"current": lambda: _current_models(settings, output), "allow_model_change": namespace.allow_model_change}
    return run_mcp(project_root(), settings, lambda: _optional_groups(settings, output), sys.stdin, sys.stdout, output, gate)


def _run_usage(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Show the tokens used so far and what is left of each limit."""
    return usage_report.run_usage(project_root(), settings, namespace.as_json, sys.stdout,
                                  stderr if stderr is not None else stderr_now())


def _run_reader(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Run seams folders or seams explain."""
    output = stderr if stderr is not None else stderr_now()
    if namespace.command == "explain":
        from codeseams.explain import run_explain

        options = {"facts": namespace.facts, "save": namespace.save, "as_json": namespace.as_json}
        return run_explain(project_root(), namespace.part, settings, lambda: _optional_groups(settings, output), options, sys.stdout, output)
    from codeseams.folder_sorting.folders import run_folders

    return run_folders(project_root(), namespace.folder, settings, lambda: _optional_groups(settings, output), namespace.as_json,
                       sys.stdout, output, namespace.move, namespace.tests, namespace.given)


def _run_untangle(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Split one function with the plan model, proven by the budget, the tests and the output commands."""
    from codeseams.untangling.untangle_cli import run_untangle

    output = stderr if stderr is not None else stderr_now()
    groups = _optional_groups(settings, output)
    options = {"no_tests_ok": namespace.no_tests_ok, "as_json": namespace.as_json}
    return run_untangle(project_root(), namespace.function, settings, options, groups, sys.stdout, output)


def _run_split(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Report on one big file, and split it when that helps or --force asks."""
    from codeseams.split_run.repo import run_target

    output = stderr if stderr is not None else stderr_now()
    options = {"classes": namespace.classes, "report": namespace.report, "cover": namespace.cover, "as_json": namespace.as_json,
               "tests": namespace.tests,
               "force": namespace.force_only or ("all" if namespace.force else None)}
    return run_target(project_root(), namespace.file, options, settings, lambda: _optional_groups(settings, output), sys.stdout, output)


def _run_packages(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """List the package candidates, propose one of them, or show or write the package map."""
    from codeseams.packaging.package_cli import run_package_map, run_packages
    from codeseams.packaging.package_proposal import run_proposal

    output = stderr if stderr is not None else stderr_now()
    if namespace.name and (namespace.show_map or namespace.write_map):
        print("Give a NAME or a map option, not both.", file=output)
        return ExitCode.TOOL_ERROR
    if namespace.name:
        return run_proposal(project_root(), namespace.name, settings, namespace.format == "json", sys.stdout, output)
    if namespace.show_map or namespace.write_map:
        return run_package_map(project_root(), namespace.write_map, namespace.format == "json", sys.stdout, output)
    return run_packages(project_root(), settings, namespace.format == "json", sys.stdout, output)


def _run_models(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """List providers or test the guess model on the bundled sample."""
    output = stderr if stderr is not None else stderr_now()
    if namespace.action == "list":
        from codeseams.model_commands.models_cli import run_models_list

        return run_models_list(settings, namespace.format == "json", sys.stdout, output)
    if namespace.action != "test":
        print("Say what to do with the models, such as seams models test.", file=output)
        return ExitCode.TOOL_ERROR
    from codeseams.model_commands.models_cli import run_models_test

    return run_models_test(project_root(), settings, namespace.sample, namespace.format == "json", sys.stdout, output)


def _run_check(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Compare the code with the saved baseline, then check that PACKAGES.md matches the packages in the code.

    A workspace config that does not parse, a baseline that cannot be read, or a baseline made with another model
    when a model is set exits 2, the last with nothing on stdout unless --allow-model-change is given.
    """
    from codeseams.package_map.package_map import PackageMapError
    from codeseams.package_map.package_map_check import check_map, render_check
    from codeseams.scoring.baseline_cli import check_baseline

    output = stderr if stderr is not None else stderr_now()
    try:
        gate = {"current": _current_models(settings, output), "allow_model_change": namespace.allow_model_change}
        compared, lines = check_baseline(project_root(), settings, gate, output)
        if compared is ExitCode.TOOL_ERROR:
            return compared
        result = check_map(project_root())
    except (PackageMapError, HelperError, SettingsError) as error:
        print(f"{error}", file=output)
        return ExitCode.TOOL_ERROR
    print("\n".join(render_check(result) + lines))
    if not result.passed:
        return ExitCode.PROBLEMS_FOUND
    return compared or ExitCode.CLEAN


def _current_models(settings: object, output: TextIO) -> list[dict[str, object]] | None:
    """Name the models set now, with digests, for comparing with a baseline. None when no model table is set.

    No local server is probed, since a check compares scores only when a model is set.
    """
    if settings is None or settings.get("model") is None:
        return None
    return _call_groups(_model_configs(settings, output), settings).identities()


def _run_baseline(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Write the baseline, scoring it when a model is set or found, or read the saved one back."""
    from codeseams.scoring.baseline_cli import run_baseline, show_baseline

    output = stderr if stderr is not None else stderr_now()
    as_json = namespace.format == "json"
    if namespace.show:
        return show_baseline(project_root(), as_json, sys.stdout, output)
    try:
        facts = collect_facts(project_root(), settings, warn=lambda message: print(message, file=output))
        return run_baseline(project_root(), facts, lambda: _baseline_score(settings, namespace, output), as_json,
                            sys.stdout)
    except HelperError as error:
        print(error, file=output)
    except (ModelError, ScoreError, SettingsError, ValueError) as error:
        print(f"Baseline error: {error}. No baseline was written.", file=output)
    return ExitCode.TOOL_ERROR


def _baseline_score(settings: object, namespace: argparse.Namespace, output: TextIO) -> tuple[dict | None, list[dict]]:
    """Score the code for the baseline with the configured or found model, or return no score and no models.

    The baseline keeps the held-out score alone, so the planning questions are not guessed.
    """
    groups = _optional_groups(settings, output)
    if groups is None:
        return None, []
    # The plan model loads only when the questions are written, so reused ones name the model that wrote them.
    report = score_project(project_root(), None, groups.model("guess"), namespace.seed,
                           warn=lambda message: print(message, file=output),
                           purpose_lines=bool(settings.get("purpose_lines", True)),
                           questions=saved_or_new(namespace.seed, namespace.new_questions, output, groups),
                           score_planning=False, include_tests=bool(settings.get("include_tests", False)),
                           before=before_score(namespace, groups, None, 1, False))
    return report, groups.with_digests(groups.entries())


def _optional_groups(settings: object, output: TextIO) -> CallGroups | None:
    """Return the run's models, or None when no model is set and none runs on this machine."""
    configs = _model_configs(settings, output)
    return None if configs is None else _call_groups(configs, settings)


def _run_score(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Run the guessing score with the configured model, or with a local server's model when none is configured.

    With no model configured and no local server found, print the structure facts and exit 0. A configured model
    is never swapped for a local one, so one that fails stops the run with exit 2.
    """
    output = stderr if stderr is not None else stderr_now()
    started = time.perf_counter()
    try:
        configs = _model_configs(settings, output)
    except SettingsError as error:
        print(f"Settings error: {error}", file=output)
        return ExitCode.TOOL_ERROR
    if configs is None:
        return run_facts(namespace, settings, stderr, NO_MODEL_HINT, report=True)
    groups = _call_groups(configs, settings)
    memory = load_guesses(project_root())
    if namespace.new_questions:
        memory["score"] = None  # new questions are asked afresh, guesses too, even when the text comes out the same
    try:
        report = score_project(project_root(), None, groups.model("guess"), namespace.seed,
                               warn=lambda message: print(message, file=output),
                               purpose_lines=bool(settings.get("purpose_lines", True)),
                               questions=saved_or_new(namespace.seed, namespace.new_questions, output, groups),
                               include_tests=bool(settings.get("include_tests", False)), guess_memory=memory,
                               guess_batch_size=guess_batch_size(groups),
                               before=before_score(namespace, groups, memory, guess_batch_size(groups), True))
    except (ModelError, ScoreError, ValueError) as error:
        print_stop("Score error: ", error, groups, output)
        return ExitCode.TOOL_ERROR
    save_guesses(project_root(), memory)
    return finish_score(namespace, settings, output, report, groups, started)


def _model_configs(settings: object, output: TextIO) -> dict[str, dict] | None:
    """Return the plan and guess model tables, from the settings or from a local server, or None when there is none.

    Any model table counts as configured, and then nothing is probed.
    """
    return group_configs(settings, lambda: find_local_model(), lambda message: print(message, file=output))


def _call_groups(configs: dict[str, dict] | None, settings: object = None) -> CallGroups:
    """Count the plan and guess calls of this run apart, priced by the project's prices or the shipped ones.

    Models load through this module, so tests can stub them.
    """
    prices = settings.get("prices") if settings is not None else None
    workers = settings.get("model_workers", 1) if settings is not None else 1
    return CallGroups(configs, lambda config: load_model(config), prices, workers)


def _run_plan(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Build a plan without changing any source file, or check or score an edited one.

    A JavaScript helper that fails stops the run with exit 2, and no plan is written.
    """
    try:
        if namespace.check:
            return run_plan_check(namespace, settings, stderr, MOVE_SECONDS)
        if namespace.score:
            return run_plan_score(namespace, settings, stderr, lambda output: _call_groups(_model_configs(settings, output), settings))
        return _make_plan(namespace, settings, stderr)
    except HelperError as error:
        print(error, file=stderr if stderr is not None else stderr_now())
        return ExitCode.TOOL_ERROR
    except MissingKey as error:  # A key that is not set stops the whole run at its first call.
        print(f"Plan error: {error}.", file=stderr if stderr is not None else stderr_now())
        return ExitCode.TOOL_ERROR


def _make_plan(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Write a fresh plan, refusing to replace an existing one without --force."""
    output = stderr if stderr is not None else stderr_now()
    path = project_root() / "seams.plan.toml"
    if path.exists() and not namespace.force and not forecast.only():
        print("Plan error: seams.plan.toml already exists. Use --force to replace it.", file=output)
        return ExitCode.TOOL_ERROR
    groups = _call_groups(_model_configs(settings, output), settings)
    model = None
    if groups.has("plan"):
        try:
            model = groups.model("plan")
        except (ModelError, ValueError) as error:
            print(f"Plan model error: {error}. Modules are unnamed and have empty purposes.", file=output)
    try:
        plan, status = build_plan(project_root(), settings, model, namespace.seed, before_plan(namespace, settings, groups))
    except PlanError as error:
        print(f"Plan error: {error}", file=output)
        return ExitCode.TOOL_ERROR
    except ModelStopped as error:
        print_stop("Plan error: ", error, groups, output)
        print("No plan was written.", file=output)
        return ExitCode.TOOL_ERROR
    if not passes_own_check(plan, settings, output):
        return ExitCode.TOOL_ERROR
    write_plan(path, plan)
    try:
        prediction = fresh_prediction(settings, plan, namespace, output, groups)
    except (ModelStopped, TooManyUnusable) as error:
        print_stop(f"Plan error: {path.name} was written, but its score was not predicted. ", error, groups, output)
        return ExitCode.TOOL_ERROR
    reliable = prediction_reliable(settings, output, groups)
    report_plan(plan, status, settings, path.name, namespace.as_json, prediction, reliable, groups)
    return ExitCode.CLEAN


def _run_apply(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Check the plan and the working tree, then move the code on a new branch and prove it. Refusals change nothing."""
    output = stderr if stderr is not None else stderr_now()
    if namespace.package:
        from codeseams.packaging.package_apply import run_package_apply

        return run_package_apply(project_root(), namespace.package, settings, namespace.as_json, output,
                                 namespace.no_tests_ok, namespace.bundled, namespace.along)
    if namespace.bundled or namespace.along:
        print("--bundled and --with go with --package.", file=output)
        return ExitCode.TOOL_ERROR
    from codeseams.applying.apply_cli import missing_runtime, run_apply

    missing = missing_runtime(project_root(), namespace.plan_file or "seams.plan.toml")
    if missing:
        print(missing, file=output)
        return ExitCode.TOOL_ERROR
    with contextlib.redirect_stdout(output if namespace.as_json else sys.stdout):
        code = run_plan_check(namespace, settings, stderr, MOVE_SECONDS, every_move=True)
    if code is not ExitCode.CLEAN:
        print("seams apply moved nothing.", file=output)
        return code

    return run_apply(project_root(), namespace.plan_file or "seams.plan.toml", settings, namespace.as_json, output,
                     namespace.move_published_entry_points)
