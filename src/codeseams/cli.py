"""Provide the command-line interface for Seams."""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, TextIO

from codeseams import __version__
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError
from codeseams.model_commands.local_model import NO_MODEL_HINT, find_local_model
from codeseams.model_rules import forecast, key_guard
from codeseams.model_rules.key_guard import HiddenKeys
from codeseams.model_rules.model_groups import CallGroups, group_configs
from codeseams.model_rules.model_names import lines as model_lines
from codeseams.model_rules.settings import SettingsError, load_settings
from codeseams.model_rules.usage import Usage
from codeseams.models import MissingKey, ModelError
from codeseams.models import load as load_model
from codeseams.planning.layout import layout, render
from codeseams.planning.plan import PlanError, build_plan, definitions_in, write_plan
from codeseams.planning.plan_check import Module, PlanFileError, check_plan, placement_problems, read_plan
from codeseams.planning.predict import PredictError, predict
from codeseams.planning.predict import render as render_prediction
from codeseams.planning.vague_names import refusals, vague_words
from codeseams.running import held, usage_report
from codeseams.running.asks import guess_asks, name_asks, score_asks
from codeseams.running.run_log import LEVELS, LOG, LogSettingError, chosen_level, logging_to
from codeseams.scoring.answer_rules import ModelStopped
from codeseams.scoring.saved_questions import (
    QUESTIONS_FILE,
    load_guesses,
    load_questions,
    questions_model,
    save_guesses,
    save_questions,
    saved_in_tests,
)
from codeseams.scoring.score import (
    ScoreError,
    TooManyUnusable,
    mark_split,
    score_project,
    scored_before,
    source_files,
    without_purposes,
    write_questions,
)
from codeseams.scoring.screens import PATIENCE, SCREEN_LINES
from codeseams.scoring.structure import collect_facts

if TYPE_CHECKING:
    from codeseams.applying.move_dry_run import DryRun

MOVE_SECONDS = 7.0
"""seams plan --check starts no module's trial move after this many seconds, so the check stays under 10."""

COMMAND_HELP = {
    "score": "Measure how many lines a newcomer reads to find the code behind a plain question. With no model set, "
             "use Ollama or LM Studio on this machine, or show the facts that need no model.",
    "plan": "Suggest small modules with one job each, and predict their score. The plan model names the modules "
            "and writes the questions, and the guess model predicts the score. Moves no code.",
    "apply": "Check a plan, then move the code to match it on a new branch, one commit per module. No model. "
             "With --package, make an agreed candidate a package instead.",
    "undo": "Revert the commits of the last seams apply on this branch. Every other commit stays.",
    "check": "Fail when PACKAGES.md does not match the packages in the code, or when the code has a structure "
             "problem that is not in the saved baseline. Calls no model. Names the models that scored the baseline. "
             "With a model set, refuse with exit 2 when the baseline was made with another model.",
    "baseline": "Save today's structure problems, and the score and models when a model is set, in "
                ".seams/baseline.json. With --show, read it back with the models that made it.",
    "untangle": "Split one long function with the plan model, keeping the split only when every new or changed "
                "function is within budget, the tests pass and the output is the same. Up to 3 attempts.",
    "split": "Say which big files can be split and how small each could get, then split the ones worth it on a new branch. "
             "Takes a file, a folder, a link to a repository, or nothing for the whole project. --force splits them anyway. Tests are never edited. Python, JavaScript and TypeScript.",
    "folders": "Suggest subfolders for a folder with too many files in it, and say which could stand alone. "
               "Moves nothing without --move.",
    "packages": "List the modules that could stand alone as packages, and the ones too thin to be worth it.",
    "explain": "Say what a codebase is for, which parts it has, where to start reading and what could be a package. "
               "Reads the code, and needs no model. With one, each part gets a plain sentence.",
    "models": "List providers or test a configured model on a bundled sample.",
    "usage": "Show the tokens Seams has used on this codebase, by day, command and model, and what is left of your limits.",
    "mcp": "Serve three read-only tools to an agent over stdio. find_code, list_modules and check_change.",
}
ALLOW_MODEL_CHANGE_HELP = {
    "check": "Compare with a baseline made with another model anyway, and say the scores come from different models.",
    "mcp": "Let check_change compare with a baseline made with another model. Agents cannot ask for this.",
}
COMMANDS = tuple(COMMAND_HELP)
CAPPED_COMMANDS = ("score", "baseline", "plan", "apply", "untangle", "split", "folders", "packages", "explain")  # and seams models test
MODELS_HELP = ("Models. Set [tool.seams.model] in pyproject.toml, or [model] in seams.toml. Planning, module naming "
               "and question writing use the plan table ([tool.seams.model.plan]) and guessing uses the guess table "
               "([tool.seams.model.guess]). Each takes what it leaves out from the base table. With no table, both "
               "use Ollama or LM Studio on this machine. Keys stay in environment variables. Put the variable name "
               "in api_key_env, for example api_key_env = \"ANTHROPIC_API_KEY\". A key written in the file stops "
               "the run. Every score names its models by provider and name only, one line per step such as Model "
               "ollama/gemma3:4b (guess), or Model none when no model made it. The terminal, the HTML report, the JSON, the "
               "baseline, plan predictions, models test and MCP results all carry these names. Every answer is "
               "checked, the module names from seams plan and the module uses from seams packages too. It must be JSON of the expected shape naming files that exist. A failed answer is asked "
               "once more with the error, so a question takes at most 2 calls. A question unusable both times is "
               "left out and the score says it rests on N of M questions. More than 20% unusable, a timeout or a "
               "provider error stops the run with exit 2. Each call waits 120 seconds unless the model table sets "
               "timeout_seconds.")
NEW_QUESTIONS_HELP = ("Write the questions and their held-out split again and save them in .seams/questions.json, "
                      "even when the saved ones still fit the code. seams score then asks every guess again too.")
QUESTIONS_HELP = ("Questions. The plan model writes plain questions from the code. 30 percent of them, rounded half "
                  "up and at least 10, are held out by the seed (--seed, default 0). Every question and its held_out "
                  "mark are saved in .seams/questions.json, and later runs of seams score, seams baseline and seams "
                  "plan reuse them while every question's code is still in its file. --new-questions writes them "
                  "again. Held-out questions are only ever guessed to score a layout. Proposing, naming and placing "
                  "modules never read them. seams score shows the held-out score next to the score on the planning "
                  "questions.")
LOG_HELP = ("Logs. --log-level debug or SEAMS_LOG=debug logs each model request. No output, log or saved file "
            "ever holds a model key. Key headers and key settings show as [key hidden].")
COST_HELP = ("Cost. seams score, plan, apply, untangle, split, packages and models test end with the run's model calls, "
             "tokens in and out, and cost, and the JSON carries them in usage. Prices are US dollars per million tokens from a "
             "table shipped with Seams for known cloud models. Set your own in [tool.seams.prices.\"MODEL\"] with "
             "input_per_mtok and output_per_mtok, and yours win. A model with no price, such as a local one, shows "
             "cost unpriced, and null in JSON. When a provider reports no token counts Seams estimates 1 token per "
             "4 characters and marks them estimated. These figures never leave your machine. --max-cost USD on "
             "score, baseline, plan, apply, untangle, split, packages and models test makes no model call whose worst case, "
             "its prompt tokens plus its max_tokens at the model's price, would take the run over USD dollars. A "
             "stopped run exits 3, says why, and its JSON has stopped_reason max_cost. A model with no price under "
             "--max-cost exits 2 before any call.")
TOKEN_HELP = ("Tokens. --estimate says how many tokens a command would take, what they would cost and how long the model "
              "would need, and sends nothing. The estimate gets closer with each run, since Seams keeps what your models "
              "took in ~/.config/seams/history.json. seams usage shows the tokens used on this codebase. To limit them, set "
              "tokens_per_run, tokens_per_day, tokens_per_month or tokens_total in [tool.seams.limits], or give a "
              "command --max-tokens N. A run stopped by a limit exits 3 with stopped_reason token_limit.")
MODELS_TEST_HELP = ("Run the guessing job on a bundled sample with a better and a worse layout. Report right first "
                    "time, seconds per question, and whether the model ranks the two layouts the right way. A wrong "
                    "ranking makes seams plan warn until a test passes.")


def build_parser() -> argparse.ArgumentParser:
    """Build the small, stable command parser."""
    parser = argparse.ArgumentParser(prog="seams", description="Find the seams in a codebase.",
                                     epilog=f"{MODELS_HELP} {QUESTIONS_HELP} {COST_HELP} {TOKEN_HELP} {LOG_HELP}")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    _add_log_options(parser, None)
    shared = argparse.ArgumentParser(add_help=False)
    _add_log_options(shared, argparse.SUPPRESS)
    subcommands = parser.add_subparsers(dest="command", metavar="COMMAND")
    for command, help_text in COMMAND_HELP.items():
        command_parser = subcommands.add_parser(command, help=help_text, description=help_text, parents=[shared])
        if command in ("score", "baseline"):
            _add_score_options(command_parser, command)
        _COMMAND_OPTIONS.get(command, lambda _: None)(command_parser)
        if command in ALLOW_MODEL_CHANGE_HELP:
            command_parser.add_argument("--allow-model-change", action="store_true", dest="allow_model_change",
                                        help=ALLOW_MODEL_CHANGE_HELP[command])
        if command in ("apply", "undo"):
            command_parser.add_argument("--json", action="store_true", dest="as_json", help="Write the result as JSON.")
        if command in CAPPED_COMMANDS:
            held.add_options(command_parser, estimate=command != "apply")  # apply calls no model
    return parser


def _add_plan_options(parser: argparse.ArgumentParser) -> None:
    """Add the seams plan options."""
    parser.add_argument("--force", action="store_true", help="Replace an existing plan.")
    parser.add_argument("--seed", type=int, default=0, help="Draw the same questions every run.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Check an edited plan with no model.")
    mode.add_argument("--score", action="store_true", help="Predict an edited plan's score. Moves nothing.")
    mode.add_argument("--new-questions", action="store_true", dest="new_questions", help=NEW_QUESTIONS_HELP)
    parser.add_argument("--plan", dest="plan_file", help="Plan file to read (default seams.plan.toml).")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Write the result as JSON.")
    parser.add_argument("--all-moves", action="store_true", dest="all_moves",
                        help="With --check, try every module's move on a scratch copy, however long it takes.")
    parser.add_argument("--move-published-entry-points", action="store_true", dest="move_published_entry_points",
                        help="With --check, allow moves that rewrite published Python entry point paths.")


def _add_apply_options(parser: argparse.ArgumentParser) -> None:
    """Add the seams apply options."""
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--plan", dest="plan_file", help="Plan file to apply (default seams.plan.toml).")
    source.add_argument("--package", dest="package", metavar="CANDIDATE",
                        help="Make this candidate from seams packages a uv or npm workspace package. No model.")
    parser.add_argument("--bundled", action="store_true",
                        help="With --package, let the main package carry the new one. No import changes, one install still gives "
                             "everything, and nothing new goes on PyPI or npm.")
    parser.add_argument("--with", action="append", dest="along", metavar="FOLDER", default=[],
                        help="With --bundled, put this folder in the same package. Can be given more than once.")
    parser.add_argument("--no-tests-ok", action="store_true", dest="no_tests_ok",
                        help="With --package, pass the standalone-install step when no tests moved with the package.")
    parser.add_argument("--move-published-entry-points", action="store_true", dest="move_published_entry_points",
                        help="Rewrite published Python entry point paths for moved objects.")


def _add_score_options(parser: argparse.ArgumentParser, command: str) -> None:
    """Add the seams score options, or the seams baseline ones."""
    parser.add_argument("--format", choices=("text", "json"), default="text",
                        help=f"Write the {command} as text or as JSON alone on stdout.")
    parser.add_argument("--seed", type=int, default=0, help="Draw the same questions every run.")
    parser.add_argument("--new-questions", action="store_true", dest="new_questions", help=NEW_QUESTIONS_HELP)
    if command == "baseline":
        parser.add_argument("--show", action="store_true", help="Read the saved baseline back.")
        return
    parser.add_argument("--facts", action="store_true", help="Show model-free structure facts.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Write facts as JSON.")
    parser.add_argument("--report", metavar="PATH", help="Write the HTML report here instead of seams-report.html.")


def _add_untangle_options(parser: argparse.ArgumentParser) -> None:
    """Add the seams untangle function and options."""
    parser.add_argument("function", help="The function to split, as FILE:NAME such as src/app.py:parse_args, or a "
                                         "NAME only one file has. Methods are Class.method.")
    parser.add_argument("--no-tests-ok", action="store_true", dest="no_tests_ok",
                        help="Go ahead when no test names the function and no output command is set.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Write the result as JSON.")


def _add_split_options(parser: argparse.ArgumentParser) -> None:
    """Add the seams split file and options."""
    parser.add_argument("file", nargs="?", default="", metavar="WHAT",
                        help="A file, a folder, or a link such as https://github.com/owner/project. With nothing, the whole project.")
    parser.add_argument("classes", nargs="*", metavar="CLASS", help="Split only these classes. By default every big one.")
    parser.add_argument("--report", action="store_true", help="Only say why and how small. No model, no changes.")
    parser.add_argument("--force", action="store_true",
                        help="Split it whatever the report says, past every reason Seams knows a safe edit for. Each edit is "
                             "listed. --force=REASON,REASON forces only those reasons.")
    parser.add_argument("--force-only", dest="force_only", metavar="REASONS", help=argparse.SUPPRESS)
    parser.add_argument("--tests", metavar="COMMAND", help="How the project runs its tests, such as \"npm test\". By default Seams works "
                                                             "it out. A link's tests only run when you give this.")
    parser.add_argument("--cover", metavar="FILE", help="A coverage.py JSON report, to say how much of the file the tests run.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Write the result as JSON.")


def _add_folders_options(parser: argparse.ArgumentParser) -> None:
    """Add the seams folders folder and options."""
    parser.add_argument("folder", nargs="?", default="", help="The folder to sort, such as src/lib. By default every crowded one.")
    given = parser.add_mutually_exclusive_group()
    given.add_argument("--packages", action="store_const", const=":packages", dest="given",
                       help="Put the files together that could be a package of their own. No model.")
    given.add_argument("--use", metavar="FILE", dest="given",
                       help="Use the folders in this file, which has the shape --json prints, so you can edit a suggestion first. No model.")
    parser.add_argument("--move", action="store_true", help="Move the files on a new branch and update the imports, in Python, "
                                                            "JavaScript and TypeScript. Paths changed in tests are listed.")
    parser.add_argument("--tests", metavar="COMMAND", help="How the project runs its tests. By default Seams works it out.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Write the result as JSON.")


def _add_explain_options(parser: argparse.ArgumentParser) -> None:
    """Add the seams explain part and options."""
    parser.add_argument("part", nargs="?", default="", metavar="PART", help="Show only this part, with every file in it.")
    parser.add_argument("--facts", action="store_true", help="Ask no model, even when one is set.")
    parser.add_argument("--save", nargs="?", const="", metavar="FILE",
                        help="Keep all of it as JSON, in docs/explain.json, or explain.json when there is no docs folder.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Write the result as JSON.")


def _split_arguments(arguments: Sequence[str] | None) -> list[str] | None:
    """Let --force stand alone or name reasons as --force=private, which argparse can't do beside a file name."""
    if arguments is None:
        arguments = sys.argv[1:]
    return [f"--force-only={item[8:]}" if item.startswith("--force=") else item for item in arguments]


def _add_log_options(parser: argparse.ArgumentParser, default: object) -> None:
    """Add --log-level and --log-file, before the command or after it."""
    parser.add_argument("--log-level", choices=tuple(LEVELS), default=default,
                        help="Log what the run does to stderr. debug is the most detail. SEAMS_LOG sets it too.")
    parser.add_argument("--log-file", default=default, metavar="PATH",
                        help="Write the log to this file too. Keys never appear in it.")


def _add_packages_options(parser: argparse.ArgumentParser) -> None:
    """Add the seams packages options."""
    parser.add_argument("name", nargs="?", metavar="NAME",
                        help="Show the full proposal for this one candidate, with what the package is for and who it "
                             "is for. Changes nothing.")
    parser.add_argument("--format", choices=("text", "json"), default="text",
                        help="Write the cards as text or as JSON alone on stdout.")
    shown = parser.add_mutually_exclusive_group()
    shown.add_argument("--map", action="store_true", dest="show_map",
                       help="Show the package map, one entry per workspace package, instead of the cards.")
    shown.add_argument("--write-map", action="store_true", dest="write_map",
                       help="Write or update PACKAGES.md, keeping hand-edited Use and When to use lines.")


def _add_models_actions(parser: argparse.ArgumentParser) -> None:
    """Add seams models test and list."""
    actions = parser.add_subparsers(dest="action", metavar="ACTION")
    test = actions.add_parser("test", help=MODELS_TEST_HELP, description=MODELS_TEST_HELP)
    test.add_argument("--format", choices=("text", "json"), default="text",
                      help="Write the result as text or as JSON alone on stdout.")
    test.add_argument("--sample", choices=("auto", "python", "typescript"), default="auto",
                      help="Which spelling of the sample to use. Auto picks TypeScript for a folder with "
                           "package.json and no Python project file.")
    held.add_options(test)
    listed = actions.add_parser("list", help="List installed providers and configured presets.")
    listed.add_argument("--format", choices=("text", "json"), default="text",
                        help="Write the list as text or as JSON alone on stdout.")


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
          "happened.", file=stderr if stderr is not None else _stderr())
    return ExitCode.TOOL_ERROR


_COMMAND_OPTIONS = {
    "plan": _add_plan_options,
    "apply": _add_apply_options,
    "packages": _add_packages_options,
    "untangle": _add_untangle_options,
    "split": _add_split_options,
    "folders": _add_folders_options,
    "explain": _add_explain_options,
    "models": _add_models_actions,
    "usage": usage_report.add_options,
}


def _run_logged(arguments: Sequence[str] | None, stderr: TextIO | None) -> ExitCode:
    """Parse the command line, start the log it asks for, and run the command."""
    parser = build_parser()
    try:
        namespace = parser.parse_args(_split_arguments(arguments))
    except SystemExit as error:
        return ExitCode(error.code)
    output = stderr if stderr is not None else _stderr()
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

        return run_undo(_cwd(), namespace.as_json, stderr if stderr is not None else _stderr())
    try:
        settings = load_settings()
    except SettingsError as error:
        output = stderr if stderr is not None else _stderr()
        print(f"Settings error: {key_guard.hide_key_shapes(str(error))}", file=output)
        return ExitCode.TOOL_ERROR
    if settings is not None:  # Embedders may stand in for the settings with None.
        key_guard.remember_variables(key_guard.key_variables(settings))
        LOG.debug("Settings from %s: %s", settings.source or "defaults", key_guard.mask_config(dict(settings.values)))
    return _dispatch_capped(namespace, settings, stderr)


def _dispatch_capped(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Run the command held to its cost cap and token limits. A stop exits 3, and a limit that cannot hold exits 2."""
    return held.run_held(lambda: _dispatch(namespace, settings, stderr), namespace, settings, _cwd(), sys.stdout,
                         stderr if stderr is not None else _stderr())


def _dispatch(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Run the command that needs settings."""
    if namespace.command == "score" and namespace.facts:
        return _run_facts(namespace, settings, stderr)
    if namespace.command == "score":
        if settings is None:  # Compatibility for embedders that have not supplied settings yet.
            print("seams score is not built yet.")
            return ExitCode.TOOL_ERROR
        return _run_score(namespace, settings, stderr)
    if namespace.command == "plan":
        return _run_plan(namespace, settings, stderr)
    if namespace.command == "apply":
        return _run_apply(namespace, settings, stderr)
    if namespace.command == "packages":
        return _run_packages(namespace, settings, stderr)
    if namespace.command == "check":
        return _run_check(settings, stderr, namespace.allow_model_change)
    if namespace.command == "baseline":
        return _run_baseline(namespace, settings, stderr)
    if namespace.command == "mcp":
        from codeseams.scoring.baseline_cli import run_mcp

        output = stderr if stderr is not None else _stderr()
        gate = {"current": lambda: _current_models(settings, output), "allow_model_change": namespace.allow_model_change}
        return run_mcp(_cwd(), settings, lambda: _optional_groups(settings, output), sys.stdin, sys.stdout, output,
                       gate)
    if namespace.command == "usage":
        return usage_report.run_usage(_cwd(), settings, namespace.as_json, sys.stdout,
                                      stderr if stderr is not None else _stderr())
    if namespace.command == "models":
        return _run_models(namespace, settings, stderr)
    if namespace.command == "untangle":
        return _run_untangle(namespace, settings, stderr)
    if namespace.command == "split":
        return _run_split(namespace, settings, stderr)
    if namespace.command in ("folders", "explain"):
        return _run_reader(namespace, settings, stderr if stderr is not None else _stderr())
    print(f"seams {namespace.command} is not built yet.")
    return ExitCode.TOOL_ERROR


def _run_reader(namespace: argparse.Namespace, settings: object, output: TextIO) -> ExitCode:
    """Run seams folders or seams explain."""
    if namespace.command == "explain":
        from codeseams.explain import run_explain

        options = {"facts": namespace.facts, "save": namespace.save, "as_json": namespace.as_json}
        return run_explain(_cwd(), namespace.part, settings, lambda: _optional_groups(settings, output), options, sys.stdout, output)
    from codeseams.folder_sorting.folders import run_folders

    return run_folders(_cwd(), namespace.folder, settings, lambda: _optional_groups(settings, output), namespace.as_json,
                       sys.stdout, output, namespace.move, namespace.tests, namespace.given)


def _run_untangle(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Split one function with the plan model, proven by the budget, the tests and the output commands."""
    from codeseams.untangling.untangle_cli import run_untangle

    output = stderr if stderr is not None else _stderr()
    groups = _optional_groups(settings, output)
    options = {"no_tests_ok": namespace.no_tests_ok, "as_json": namespace.as_json}
    return run_untangle(_cwd(), namespace.function, settings, options, groups, sys.stdout, output)


def _run_split(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Report on one big file, and split it when that helps or --force asks."""
    from codeseams.split_run.repo import run_target

    output = stderr if stderr is not None else _stderr()
    options = {"classes": namespace.classes, "report": namespace.report, "cover": namespace.cover, "as_json": namespace.as_json,
               "tests": namespace.tests,
               "force": namespace.force_only or ("all" if namespace.force else None)}
    return run_target(_cwd(), namespace.file, options, settings, lambda: _optional_groups(settings, output), sys.stdout, output)


def _run_packages(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """List the package candidates, propose one of them, or show or write the package map."""
    from codeseams.packaging.package_cli import run_package_map, run_packages
    from codeseams.packaging.package_proposal import run_proposal

    output = stderr if stderr is not None else _stderr()
    if namespace.name and (namespace.show_map or namespace.write_map):
        print("Give a NAME or a map option, not both.", file=output)
        return ExitCode.TOOL_ERROR
    if namespace.name:
        return run_proposal(_cwd(), namespace.name, settings, namespace.format == "json", sys.stdout, output)
    if namespace.show_map or namespace.write_map:
        return run_package_map(_cwd(), namespace.write_map, namespace.format == "json", sys.stdout, output)
    return run_packages(_cwd(), settings, namespace.format == "json", sys.stdout, output)


def _run_models(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """List providers or test the guess model on the bundled sample."""
    output = stderr if stderr is not None else _stderr()
    if namespace.action == "list":
        from codeseams.model_commands.models_cli import run_models_list

        return run_models_list(settings, namespace.format == "json", sys.stdout, output)
    if namespace.action != "test":
        print("Say what to do with the models, such as seams models test.", file=output)
        return ExitCode.TOOL_ERROR
    from codeseams.model_commands.models_cli import run_models_test

    return run_models_test(_cwd(), settings, namespace.sample, namespace.format == "json", sys.stdout, output)


def _run_check(settings: object, stderr: TextIO | None, allow_model_change: bool = False) -> ExitCode:
    """Compare the code with the saved baseline, then check that PACKAGES.md matches the packages in the code.

    A workspace config that does not parse, a baseline that cannot be read, or a baseline made with another model
    when a model is set exits 2, the last with nothing on stdout unless *allow_model_change* is true.
    """
    from codeseams.package_map.package_map import PackageMapError
    from codeseams.package_map.package_map_check import check_map, render_check
    from codeseams.scoring.baseline_cli import check_baseline

    output = stderr if stderr is not None else _stderr()
    try:
        gate = {"current": _current_models(settings, output), "allow_model_change": allow_model_change}
        compared, lines = check_baseline(_cwd(), settings, gate, output)
        if compared is ExitCode.TOOL_ERROR:
            return compared
        result = check_map(_cwd())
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

    output = stderr if stderr is not None else _stderr()
    as_json = namespace.format == "json"
    if namespace.show:
        return show_baseline(_cwd(), as_json, sys.stdout, output)
    try:
        facts = collect_facts(_cwd(), settings, warn=lambda message: print(message, file=output))
        return run_baseline(_cwd(), facts, lambda: _baseline_score(settings, namespace, output), as_json,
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
    report = score_project(_cwd(), None, groups.model("guess"), namespace.seed,
                           warn=lambda message: print(message, file=output),
                           purpose_lines=bool(settings.get("purpose_lines", True)),
                           questions=_saved_or_new(namespace.seed, namespace.new_questions, output, groups),
                           score_planning=False, include_tests=bool(settings.get("include_tests", False)),
                           before=_before_score(namespace, groups, None, 1, False))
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
    output = stderr if stderr is not None else _stderr()
    started = time.perf_counter()
    try:
        configs = _model_configs(settings, output)
    except SettingsError as error:
        print(f"Settings error: {error}", file=output)
        return ExitCode.TOOL_ERROR
    if configs is None:
        return _run_facts(namespace, settings, stderr, NO_MODEL_HINT, report=True)
    groups = _call_groups(configs, settings)
    memory = load_guesses(_cwd())
    if namespace.new_questions:
        memory["score"] = None  # new questions are asked afresh, guesses too, even when the text comes out the same
    try:
        report = score_project(_cwd(), None, groups.model("guess"), namespace.seed,
                               warn=lambda message: print(message, file=output),
                               purpose_lines=bool(settings.get("purpose_lines", True)),
                               questions=_saved_or_new(namespace.seed, namespace.new_questions, output, groups),
                               include_tests=bool(settings.get("include_tests", False)), guess_memory=memory,
                               guess_batch_size=_guess_batch_size(groups),
                               before=_before_score(namespace, groups, memory, _guess_batch_size(groups), True))
    except (ModelError, ScoreError, ValueError) as error:
        _print_stop("Score error: ", error, groups, output)
        return ExitCode.TOOL_ERROR
    save_guesses(_cwd(), memory)
    return _finish_score(namespace, settings, output, report, groups, started)


def _finish_score(
    namespace: argparse.Namespace, settings: object, output: TextIO, report: dict,
    groups: CallGroups, started: float,
) -> ExitCode:
    """Add separated timing, write the report, and render a completed score."""
    report.update(groups.as_json())
    elapsed, model_seconds = time.perf_counter() - started, groups.model_seconds()
    seams_seconds = max(0.0, elapsed - model_seconds)
    report["timing"] = {"elapsed_seconds": round(elapsed, 6), "model_seconds": round(model_seconds, 6),
                        "seams_seconds": round(seams_seconds, 6)}
    shown = _write_html(namespace, settings, report, None, output)
    if shown is None:
        return ExitCode.TOOL_ERROR
    if namespace.format == "json":
        print(json.dumps({**report, "report_file": shown}, sort_keys=True))
    else:
        _print_score(report)
        print("\n".join(groups.lines()))
        print(f"Timing: command to report {elapsed:.3f}s; model {model_seconds:.3f}s; Seams {seams_seconds:.3f}s.")
        print(f"Report written to {shown}.")
    return ExitCode.CLEAN


def _guess_batch_size(groups: CallGroups) -> int:
    """Batch only the shipped providers that implement the compact protocol.

    A provider table can be supplied by a test or plug-in while returning a
    different model object, so the object check prevents changing that
    provider's established prompt contract.
    """
    model = groups.model("guess").model
    return 5 if type(model).__name__ in {"Ollama", "Command"} else 1


def _write_html(
    namespace: argparse.Namespace, settings: object, score: dict | None, facts: dict | None, output: TextIO,
) -> str | None:
    """Write the HTML report and return its path as people see it, or None when the JS helper fails."""
    from codeseams.scoring.html_report import report_path, shown_path, write_report

    try:
        # The score already warned about any file it left out, so the facts for the report stay quiet.
        facts = facts if facts is not None else collect_facts(_cwd(), settings, warn=lambda _: None)
    except HelperError as error:
        print(error, file=output)
        return None
    path = write_report(report_path(_cwd(), namespace.report), score, facts, score["models"] if score else [])
    return shown_path(path, _cwd())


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
            return _run_plan_check(namespace, settings, stderr)
        if namespace.score:
            return _run_plan_score(namespace, settings, stderr)
        return _make_plan(namespace, settings, stderr)
    except HelperError as error:
        print(error, file=stderr if stderr is not None else _stderr())
        return ExitCode.TOOL_ERROR
    except MissingKey as error:  # A key that is not set stops the whole run at its first call.
        print(f"Plan error: {error}.", file=stderr if stderr is not None else _stderr())
        return ExitCode.TOOL_ERROR


def _make_plan(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Write a fresh plan, refusing to replace an existing one without --force."""
    output = stderr if stderr is not None else _stderr()
    path = _cwd() / "seams.plan.toml"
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
        plan, status = build_plan(_cwd(), settings, model, namespace.seed, _before_plan(namespace, settings, groups))
    except PlanError as error:
        print(f"Plan error: {error}", file=output)
        return ExitCode.TOOL_ERROR
    except ModelStopped as error:
        _print_stop("Plan error: ", error, groups, output)
        print("No plan was written.", file=output)
        return ExitCode.TOOL_ERROR
    if not _passes_own_check(plan, settings, output):
        return ExitCode.TOOL_ERROR
    write_plan(path, plan)
    try:
        prediction = _fresh_prediction(settings, plan, namespace, output, groups)
    except (ModelStopped, TooManyUnusable) as error:
        _print_stop(f"Plan error: {path.name} was written, but its score was not predicted. ", error, groups, output)
        return ExitCode.TOOL_ERROR
    reliable = _prediction_reliable(settings, output, groups)
    _report_plan(plan, status, settings, path.name, namespace.as_json, prediction, reliable, groups)
    return ExitCode.CLEAN


def _prediction_reliable(settings: object, output: TextIO, groups: CallGroups) -> bool:
    """Warn and return False when seams models test marked the guess model config unreliable.

    A config that was never tested, or whose last test passed, is reliable.
    """
    from codeseams.model_commands.models_cli import plan_warning

    warning = plan_warning(_cwd(), groups.configs.get("guess", {}), bool(settings.get("purpose_lines", True)))
    if warning is not None:
        print(warning, file=output)
    return warning is None


def _passes_own_check(plan: dict[str, object], settings: object, output: TextIO) -> bool:
    """Run the check seams apply runs on a fresh plan, and refuse to write one whose code problems it finds.

    Names are left to the developer. Vague names are reported with a suggestion, and with no model the modules are
    unnamed. Import cycles the code already has are shown as warnings.
    """
    result = check_plan(_cwd(), settings, _plan_modules(plan))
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


def _report_plan(
    plan: dict[str, object], status: str, settings: object, file_name: str, as_json: bool,
    prediction: dict[str, object] | None, reliable: bool, groups: CallGroups,
) -> None:
    """Show the plan next to today's layout, and the predicted score, as text or as JSON alone on stdout."""
    trees = layout(_cwd(), settings, plan)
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


def _fresh_prediction(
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
        return _predict(settings, definitions_in(_cwd(), settings), _plan_modules(plan), namespace.seed, True, output,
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
    files = source_files(_cwd(), include_tests=include_tests)
    questions = _questions(seed, save, output, groups, new, files)
    memory = load_guesses(_cwd())
    prediction = predict(_cwd(), definitions, modules, None, guess_model, seed, questions, memory,
                         bool(settings.get("purpose_lines", True)), include_tests)
    if save:
        save_guesses(_cwd(), memory)
    return prediction


def _before_score(namespace: argparse.Namespace, groups: CallGroups, memory: dict | None, batch: int, planning: bool):
    """Return what forecasts a score once its files are read. A score whose guesses are all saved makes no call."""

    def before(files: list, shown: list) -> None:
        saved = None if namespace.new_questions else load_questions(_cwd(), files, namespace.seed)
        known = saved is not None and scored_before(memory, groups.model("guess"), shown, saved, namespace.seed, planning)
        forecast.before([] if known else score_asks(files, shown, saved, namespace.seed, batch, planning), groups)

    return before


def _before_plan(namespace: argparse.Namespace, settings: object, groups: CallGroups):
    """Return what forecasts a plan once its modules are drawn. It names them, then guesses on both layouts."""

    def before(modules: list) -> None:
        asks = name_asks(modules) if groups.has("plan") and modules else []
        if groups.has("guess"):
            asks += _prediction_asks(settings, namespace.seed, namespace.new_questions)
        forecast.before(asks, groups)

    return before


def _prediction_asks(settings: object, seed: int, new: bool = False) -> list:
    """List the guesses on today's layout and on the planned one, whose file list is about as long."""
    files = source_files(_cwd(), include_tests=bool(settings.get("include_tests", False)))
    shown = files if settings.get("purpose_lines", True) else without_purposes(files)
    asks = score_asks(files, shown, None if new else load_questions(_cwd(), files, seed), seed, 1, False)
    return asks + guess_asks(shown, sum(ask.group == "guess" for ask in asks))


def _saved_or_new(seed: int, new: bool, output: TextIO, groups: CallGroups):
    """Return the question source of seams score and seams baseline. It reuses or writes the questions, and saves."""
    return lambda files: _questions(seed, True, output, groups, new, files)


def _questions(
    seed: int, save: bool, output: TextIO, groups: CallGroups, new: bool = False, files: list | None = None,
) -> list[dict[str, object]]:
    """Reuse the saved questions and their split, or have the plan model write them and save them when asked to.

    With *new* the saved questions are ignored and written again.
    """
    root = _cwd()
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


def _run_plan_score(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Predict the score of a hand-edited plan with the guess model. No file is written or moved."""
    output = stderr if stderr is not None else _stderr()
    path = _cwd() / (namespace.plan_file or "seams.plan.toml")
    try:
        modules = read_plan(path)
    except PlanFileError as error:
        print(f"Plan error. {error}", file=output)
        return ExitCode.TOOL_ERROR
    skipped: dict[str, int] = {}
    definitions = definitions_in(_cwd(), settings, skipped)
    problems = placement_problems(definitions, modules, skipped)
    if problems:
        print("\n".join(problems))
        print("The plan cannot be scored until it places every definition exactly once.")
        return ExitCode.PROBLEMS_FOUND
    groups = _call_groups(_model_configs(settings, output), settings)
    if not groups.has("guess"):
        print("seams plan --score needs a model. Set one in [tool.seams.model], or start Ollama or LM Studio.",
              file=output)
        return ExitCode.TOOL_ERROR
    try:
        forecast.before(_prediction_asks(settings, namespace.seed), groups)
        prediction = _predict(settings, definitions, modules, namespace.seed, False, output, groups)
    except (ModelError, ScoreError, PredictError, ValueError) as error:
        _print_stop("Prediction error. ", error, groups, output)
        return ExitCode.TOOL_ERROR
    reliable = _prediction_reliable(settings, output, groups)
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


def _run_plan_check(
    namespace: argparse.Namespace, settings: object, stderr: TextIO | None, every_move: bool = False,
) -> ExitCode:
    """Check a hand-edited plan against the code. Problems go to stdout, warnings and errors to stderr.

    Each module's move is tried on a scratch copy, so every blocker seams apply would stop at is listed. No trial
    starts after MOVE_SECONDS unless *every_move* or --all-moves is set, as seams apply sets it.
    """
    output = stderr if stderr is not None else _stderr()
    path = _cwd() / (namespace.plan_file or "seams.plan.toml")
    started = time.monotonic()
    try:
        modules = read_plan(path)
        result = check_plan(_cwd(), settings, modules)
        limit = None if every_move or getattr(namespace, "all_moves", False) else started + MOVE_SECONDS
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
        _print_untried(dry_run)
        return ExitCode.PROBLEMS_FOUND
    print(f"The plan is valid. It places all {result.definitions} definitions once in {result.modules} modules "
          "and adds no import cycle.")
    _print_untried(dry_run)
    return ExitCode.CLEAN


def _print_untried(dry_run: DryRun) -> None:
    """Say how many module moves the time limit left untried and how to try them all."""
    if dry_run.tried < dry_run.total:
        print(f"Seams tried the moves of {dry_run.tried} of {dry_run.total} modules within the "
              f"{MOVE_SECONDS:g}-second limit. seams apply tries all of them before it changes anything, and "
              "seams plan --check --all-moves tries them all now.")


def _move_blockers(settings: object, modules: list[Module], unsure: set[str], limit: float | None,
                   move_published: bool = False) -> DryRun:
    """Try the moves on a scratch copy, none starting after *limit*, and return what would stop seams apply.

    Modules with a plan problem are left out, since their moves are not settled yet.
    """
    from codeseams.applying.move_dry_run import find_blockers

    checked = frozenset(settings.get("runtime_imports_checked", []) if hasattr(settings, "get") else [])
    return find_blockers(_cwd(), modules, frozenset(unsure), checked, limit, move_published)


def _run_apply(namespace: argparse.Namespace, settings: object, stderr: TextIO | None) -> ExitCode:
    """Check the plan and the working tree, then move the code on a new branch and prove it. Refusals change nothing."""
    output = stderr if stderr is not None else _stderr()
    if namespace.package:
        from codeseams.packaging.package_apply import run_package_apply

        return run_package_apply(_cwd(), namespace.package, settings, namespace.as_json, output,
                                 namespace.no_tests_ok, namespace.bundled, namespace.along)
    if namespace.bundled or namespace.along:
        print("--bundled and --with go with --package.", file=output)
        return ExitCode.TOOL_ERROR
    from codeseams.applying.apply_cli import missing_runtime, run_apply

    missing = missing_runtime(_cwd(), namespace.plan_file or "seams.plan.toml")
    if missing:
        print(missing, file=output)
        return ExitCode.TOOL_ERROR
    with contextlib.redirect_stdout(output if namespace.as_json else sys.stdout):
        code = _run_plan_check(namespace, settings, stderr, every_move=True)
    if code is not ExitCode.CLEAN:
        print("seams apply moved nothing.", file=output)
        return code

    return run_apply(_cwd(), namespace.plan_file or "seams.plan.toml", settings, namespace.as_json, output,
                     namespace.move_published_entry_points)


def _run_facts(
    namespace: argparse.Namespace, settings: object, stderr: TextIO | None, hint: str = "", report: bool = False,
) -> ExitCode:
    """Print the model-free structure facts, or stop with exit 2 when the JS helper fails.

    A *hint* ends the text output once. With JSON on stdout it goes to stderr instead, so stdout stays JSON. With
    *report*, a seams score that found no model also writes the HTML report, which then shows Model none.
    """
    output = stderr if stderr is not None else _stderr()
    try:
        facts = collect_facts(_cwd(), settings, warn=lambda message: print(message, file=output))
    except HelperError as error:
        print(error, file=output)
        return ExitCode.TOOL_ERROR
    facts["models"] = []  # The structure facts need no model, so they name none.
    facts["usage"] = Usage().as_json()
    if report:
        facts["report_file"] = _write_html(namespace, settings, None, facts, output)
    as_json = namespace.as_json or getattr(namespace, "format", "text") == "json"
    if as_json:
        print(json.dumps(facts, indent=2, sort_keys=True))
    else:
        _print_facts(facts)
        print(Usage().line())
        print("\n".join(model_lines(facts["models"])))
        if report:
            print(f"Report written to {facts['report_file']}.")
    if hint:
        print(hint, file=output if as_json else sys.stdout)
    return ExitCode.CLEAN


def _stderr() -> TextIO:
    return sys.stderr


def _cwd():
    """Get the project directory only when a structure scan needs it."""
    from pathlib import Path

    return Path.cwd()


def _print_facts(facts: dict[str, object]) -> None:
    """Print a short terminal report for the model-free facts."""
    largest = facts["largest_file"]
    print(f"Source: {facts['source_lines']} lines in {facts['source_files']} files")
    if largest is None:
        print("Largest file: none")
    else:
        print(f"Largest file: {largest['path']} has {largest['lines']} lines ({largest['share_pct']:.1f}%)")
    _print_items("Files over line limit", facts["files_over_line_limit"], "path", "lines")
    _print_items("Functions over complexity budget", facts["functions_over_complexity"], "function", "complexity")
    _print_items("Functions over line limit", facts["functions_over_line_limit"], "function", "lines")
    _print_items("Files without a one-line purpose", facts["files_without_purpose"])
    _print_items("Vague module names", facts["vague_module_names"])


def _print_stop(prefix: str, error: Exception, groups: CallGroups, output: TextIO) -> None:
    """Say why a run stopped and the calls it made, retries included, in one line, then any unusable answers."""
    reason = str(error).rstrip(".")
    calls = f" {groups.lines()[0]}" if groups.total().calls else ""
    print(f"{prefix}{reason}.{calls}", file=output)
    for item in getattr(error, "unusable", []):
        print(f"  Unusable {item['id']}. {item['error']}", file=output)


def _print_score(report: dict[str, object]) -> None:
    """Print a short score in newcomer language."""
    if report["usable_question_count"] < 30:
        print(f"Based on {report['question_count']} questions")
    else:
        print(f"Scored {report['question_count']} held-out questions")
    print(f"The score rests on {report['question_count']} of {report['asked_question_count']} questions.")
    print(held_out_line(report))
    print(planning_line(report))
    print(f"Median lines read: {report['median_lines_read']}")
    if "median_screens_quick" in report:
        print(screens_line(report))
    print(f"First-file hit rate: {report['first_file_share']:.1%}")
    print(f"Missed questions: {report['missed_share']:.1%}")
    unusable = report["unusable"]
    print(f"Unusable answers: {len(unusable)}. Each question with one is left out of the score.")
    for item in unusable:
        print(f"  {item['id']}. {item['error']}")
    worst = sorted(report["questions"], key=lambda item: item["lines_read"], reverse=True)[:3]
    if worst:
        print("Worst questions:")
        for item in worst:
            print(f"  Reads about {item['lines_read']} lines to find {item['question']}")


def screens_line(report: dict[str, object]) -> str:
    """Say the reading in screens, the one measure that is fair between one big file and many small ones."""
    return (f"Median screens of {SCREEN_LINES} lines until the answer shows: {report['median_screens_quick']:g} for a quick "
            f"reader who rules out a wrong file at its first screen, {report['median_screens_careful']:g} for one who reads it all\n"
            f"Answered within {PATIENCE} screens: {report['found_soon_quick']:.0%} for the quick reader, "
            f"{report['found_soon_careful']:.0%} for the careful one")


def held_out_line(report: dict[str, object]) -> str:
    """Say the held-out score as its own number, on questions never used to plan."""
    score = report.get("held_out_score") or report
    return (f"Held-out score: median lines read {score['median_lines_read']}, first file right "
            f"{score['first_file_share']:.1%}, on {score['question_count']} held-out questions kept aside from "
            "planning.")


def planning_line(report: dict[str, object]) -> str:
    """Say the score on the planning questions, next to the held-out one, or that there were none to score."""
    score = report.get("planning_score")
    if not score:
        return "Planning score: none, because every question was held out."
    return (f"Planning score: median lines read {score['median_lines_read']}, first file right "
            f"{score['first_file_share']:.1%}, on {score['question_count']} planning questions.")


def _print_items(title: str, values: object, name: str | None = None, measure: str | None = None) -> None:
    """Print one list from the terminal report."""
    values = list(values)
    print(f"{title}: {len(values)}")
    for value in values:
        if name is None:
            print(f"  {value}")
        else:
            print(f"  {value[name]} ({value[measure]})")

