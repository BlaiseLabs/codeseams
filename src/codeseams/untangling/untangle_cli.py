"""Run seams untangle from the command line and report the attempts, the kept functions and the run's model use."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TextIO

from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError
from codeseams.model_rules import forecast
from codeseams.model_rules.forecast import Ask, text_tokens
from codeseams.model_rules.model_groups import CallGroups
from codeseams.model_rules.usage import Usage
from codeseams.models import ModelError
from codeseams.proving.proof import ProofConfigError
from codeseams.untangling.untangle import MAX_ATTEMPTS, Budget, Outcome, Refused, Untangler, untangle_proof
from codeseams.untangling.untangle_target import Target, TargetError, find_target, tests_mention

NO_MODEL = ("seams untangle needs a model to propose the split. Set one in [tool.seams.model], or start Ollama or "
            "LM Studio.")


def run_untangle(
    root: Path, wanted: str, settings: object, options: dict[str, bool], groups: CallGroups | None,
    stdout: TextIO, stderr: TextIO,
) -> ExitCode:
    """Split one function, or refuse with exit 2 before any model call. *options* holds no_tests_ok and as_json.

    Exit 0 when an attempt is kept, 1 after 3 rejections with every file as it was, 2 when it cannot run.
    """
    try:
        target = find_target(root, wanted, settings)
        proof = untangle_proof(settings)
        _refuse_unproven(root, settings, target, proof, options["no_tests_ok"])
        if groups is None or not groups.has("plan"):
            raise Refused(NO_MODEL)
        budget = Budget(int(settings.get("max_complexity", 15)), int(settings.get("max_function_lines", 40)))
        untangler = Untangler(root, target, budget, proof, groups.model("plan"))
        forecast.before([Ask(sum(len(item["content"]) for item in untangler.messages([])),
                             round(1.2 * text_tokens(target.source())))], groups)
        untangler.start()
        outcome = untangler.run()
    except (TargetError, ProofConfigError, Refused, HelperError) as error:
        print(f"Untangle error. {error}", file=stderr)
        print(_calls_line(groups), file=stderr)
        return ExitCode.TOOL_ERROR
    except (ModelError, ValueError) as error:
        print(f"Untangle error. {str(error).rstrip('.')}. No file was changed.", file=stderr)
        print(_calls_line(groups), file=stderr)
        return ExitCode.TOOL_ERROR
    _report(target, budget, outcome, groups, options["as_json"], stdout)
    return ExitCode.CLEAN if outcome.accepted else ExitCode.PROBLEMS_FOUND


def _refuse_unproven(root: Path, settings: object, target: Target, proof: object, no_tests_ok: bool) -> None:
    """Refuse when no test runs the function and no output command covers it, unless --no-tests-ok is given."""
    tested = proof.test_command is not None and tests_mention(root, settings, target.name)
    if tested or proof.output_commands or no_tests_ok:
        return
    raise Refused(f"No test names {target.name} and no output_commands are set in [tool.seams.proof], so nothing "
                  "could prove the split changes nothing. Add a test, set output_commands, or pass --no-tests-ok. "
                  "No model was called and nothing was changed.")


def _calls_line(groups: CallGroups | None) -> str:
    """Say the calls the run made, 0 when it stopped before any."""
    return groups.lines()[0] if groups is not None else f"This run made {Usage().words()}."


def _report(target: Target, budget: Budget, outcome: Outcome, groups: CallGroups, as_json: bool,
            stdout: TextIO) -> None:
    """Show the outcome as text, or as JSON alone on stdout."""
    if as_json:
        print(json.dumps(_as_json(target, budget, outcome, groups), indent=2), file=stdout)
        return
    print("\n".join(_lines(target, outcome) + groups.lines()), file=stdout)


def _as_json(target: Target, budget: Budget, outcome: Outcome, groups: CallGroups) -> dict[str, object]:
    """Return the outcome with its attempts, the kept functions, the limits, usage and models."""
    attempts = [{"attempt": number, "accepted": False, "reasons": reasons}
                for number, reasons in enumerate(outcome.rejected, start=1)]
    if outcome.accepted:
        attempts.append({"attempt": len(attempts) + 1, "accepted": True, "reasons": []})
    functions = [{"name": item.name, "complexity": item.complexity, "lines": item.lines} for item in outcome.functions]
    return {"function": target.shown, "file": target.path, "accepted": outcome.accepted, "attempts": attempts,
            "functions": functions, "limits": {"complexity": budget.complexity, "lines": budget.lines},
            **groups.as_json()}


def _lines(target: Target, outcome: Outcome) -> list[str]:
    """Say each rejected attempt with its reasons, then what was kept, in plain sentences."""
    lines = [f"Attempt {number} was rejected. {'. '.join(reasons)}."
             for number, reasons in enumerate(outcome.rejected, start=1)]
    if not outcome.accepted:
        kept = f"{target.shown} stays as it was. All {MAX_ATTEMPTS} attempts were rejected and no file changed."
        return [*lines, kept]
    count = len(outcome.functions)
    lines.append(f"Untangled {target.shown} on attempt {len(outcome.rejected) + 1}. It is now {count} "
                 f"function{'s' if count != 1 else ''}, each within budget, and the proof passed.")
    return lines + [f"  {item.name} has complexity {item.complexity} and {item.lines} lines."
                    for item in outcome.functions]
