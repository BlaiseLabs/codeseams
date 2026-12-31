"""Run seams baseline, seams check against the baseline, and seams mcp, with the models each result names."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from codeseams.exits import ExitCode
from codeseams.model_rules.model_names import lines as model_lines
from codeseams.scoring import baseline


def run_baseline(
    root: Path, facts: dict[str, Any], score: Callable[[], tuple[dict | None, list[dict]]], as_json: bool,
    stdout: TextIO,
) -> ExitCode:
    """Write today's problems, and the score and models when a model is set, to .seams/baseline.json.

    *score* returns the score and the models that made it, or None and no models when no model is set.
    """
    report, models = score()
    document = baseline.build(baseline.problems(facts), report, models)
    baseline.write(root, document)
    if as_json:
        print(json.dumps(document, indent=2, sort_keys=True), file=stdout)
        return ExitCode.CLEAN
    count = len(document["problems"])
    print(f"Wrote {baseline.BASELINE_FILE.as_posix()} with {count} problem{'s' if count != 1 else ''}.", file=stdout)
    print("\n".join(_summary(document) + model_lines(document["models"])), file=stdout)
    return ExitCode.CLEAN


def show_baseline(root: Path, as_json: bool, stdout: TextIO, stderr: TextIO) -> ExitCode:
    """Read the saved baseline back with the models that made it, never the ones configured now."""
    try:
        saved = baseline.read(root)
    except baseline.BaselineError as error:
        print(error, file=stderr)
        return ExitCode.TOOL_ERROR
    shown = {**saved, "models": baseline.recorded_models(saved)}
    if as_json:
        print(json.dumps(shown, indent=2, sort_keys=True), file=stdout)
        return ExitCode.CLEAN
    count = len(saved["problems"])
    print(f"The baseline in {baseline.BASELINE_FILE.as_posix()} has {count} problem{'s' if count != 1 else ''}.",
          file=stdout)
    print("\n".join(_summary(shown) + model_lines(shown["models"])), file=stdout)
    return ExitCode.CLEAN


def _summary(document: dict[str, Any]) -> list[str]:
    """Say the saved score in newcomer words, or that it has none."""
    score = document.get("score")
    if not isinstance(score, dict):
        return ["No model scored it, so it holds the structure problems alone."]
    return [f"Median lines read {score.get('median_lines_read')} on {score.get('question_count')} held-out questions.",
            f"First-file hit rate {float(score.get('first_file_share', 0)):.1%}."]


def check_baseline(
    root: Path, settings: object, gate: dict[str, Any], stderr: TextIO,
) -> tuple[ExitCode | None, list[str]]:
    """Compare the working tree with the saved baseline, and return the exit code and the lines to print.

    The code is None when there is no baseline to compare with. A baseline that cannot be read, or one made with
    another model, prints one sentence on stderr and gives exit 2 with nothing to print on stdout. *gate* holds the
    current models and allow_model_change, as baseline_check.check_tree takes them.
    """
    from codeseams.scoring import baseline_check

    if not baseline.exists(root):
        return None, []
    try:
        result = baseline_check.check_tree(root, root, settings, lambda message: print(message, file=stderr),
                                           with_map=False, **gate)
    except baseline.BaselineError as error:
        print(error, file=stderr)
        return ExitCode.TOOL_ERROR, []
    if "refused" in result:
        print(result["refused"], file=stderr)
        return ExitCode.TOOL_ERROR, []
    return (ExitCode.CLEAN if not result["new_problems"] else ExitCode.PROBLEMS_FOUND), baseline_check.render(result)


def run_mcp(root: Path, settings: object, groups: Callable[[], Any], stdin: TextIO, stdout: TextIO,
            stderr: TextIO, gate: dict[str, Any] | None = None) -> ExitCode:
    """Serve the three read-only tools over stdio until the client closes the stream.

    *gate* holds a callable for the current models and allow_model_change, as Tools takes them. Only the developer
    who starts the server can allow a model change. No tool takes it as an argument.
    """
    from codeseams.js_files.js_helper import HelperError
    from codeseams.mcp_server import serve
    from codeseams.mcp_tools import Tools
    from codeseams.model_rules.spend import SpendNotKept, TokenLimitReached
    from codeseams.models import ModelError
    from codeseams.package_map.package_map import PackageMapError
    from codeseams.scoring.baseline_check import RefError
    from codeseams.scoring.score import ScoreError

    tools = Tools(root, settings, groups, lambda message: print(message, file=stderr), **(gate or {}))
    expected = (TokenLimitReached, SpendNotKept, ModelError, ScoreError, ValueError, baseline.BaselineError, RefError, HelperError, PackageMapError)
    serve(tools, stdin, stdout, expected)
    return ExitCode.CLEAN
