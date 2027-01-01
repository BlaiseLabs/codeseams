"""Define every seams command, its options and its help text."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from codeseams import __version__
from codeseams.running import held, usage_report
from codeseams.running.run_log import LEVELS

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


def split_arguments(arguments: Sequence[str] | None) -> list[str] | None:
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
