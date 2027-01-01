"""Show what seams score found as text, JSON or the HTML report."""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import TextIO

from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError
from codeseams.model_rules.model_groups import CallGroups
from codeseams.model_rules.model_names import lines as model_lines
from codeseams.model_rules.usage import Usage
from codeseams.running.console import project_root, stderr_now
from codeseams.scoring.score_text import print_facts, print_score
from codeseams.scoring.structure import collect_facts


def finish_score(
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
        print_score(report)
        print("\n".join(groups.lines()))
        print(f"Timing: command to report {elapsed:.3f}s; model {model_seconds:.3f}s; Seams {seams_seconds:.3f}s.")
        print(f"Report written to {shown}.")
    return ExitCode.CLEAN


def guess_batch_size(groups: CallGroups) -> int:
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
        facts = facts if facts is not None else collect_facts(project_root(), settings, warn=lambda _: None)
    except HelperError as error:
        print(error, file=output)
        return None
    path = write_report(report_path(project_root(), namespace.report), score, facts, score["models"] if score else [])
    return shown_path(path, project_root())


def run_facts(
    namespace: argparse.Namespace, settings: object, stderr: TextIO | None, hint: str = "", report: bool = False,
) -> ExitCode:
    """Print the model-free structure facts, or stop with exit 2 when the JS helper fails.

    A *hint* ends the text output once. With JSON on stdout it goes to stderr instead, so stdout stays JSON. With
    *report*, a seams score that found no model also writes the HTML report, which then shows Model none.
    """
    output = stderr if stderr is not None else stderr_now()
    try:
        facts = collect_facts(project_root(), settings, warn=lambda message: print(message, file=output))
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
        print_facts(facts)
        print(Usage().line())
        print("\n".join(model_lines(facts["models"])))
        if report:
            print(f"Report written to {facts['report_file']}.")
    if hint:
        print(hint, file=output if as_json else sys.stdout)
    return ExitCode.CLEAN
