"""Run seams packages NAME: propose one module as a package, saying what it is for and who it is for."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TextIO

from codeseams.model_rules import forecast
from codeseams.scoring.answer_rules import ModelStopped
from codeseams.applying.apply import ApplyRefused
from codeseams.exits import ExitCode
from codeseams.model_rules.forecast import Ask, OneModel
from codeseams.js_files.js_helper import HelperError
from codeseams.models import MissingKey, Model, ModelError, UnusableAnswer, ask_json
from codeseams.packaging.package_cli import PROMPT_SOURCE_LIMIT, _model
from codeseams.packaging.package_index import is_test_path
from codeseams.packaging.package_js import PackageScan, find_js_packages
from codeseams.packaging.package_js_spec import js_package_spec
from codeseams.packaging.package_spec import chosen, python_spec
from codeseams.package_map.package_text import NO_DESCRIPTION, model_use, written_use
from codeseams.packaging.packages import Facts, find_packages, module_tree
from codeseams.scoring.source_outline import outline
from codeseams.model_rules.usage import Usage

ANSWER_MAX_TOKENS = 200
SHOWN_CALLERS = 5
NO_AUDIENCE = "not worked out, because that takes a model and none answered"
ANSWER_SCHEMA: dict[str, object] = {
    "type": "object", "required": ["purpose", "who"],
    "properties": {"purpose": {"type": "string", "minLength": 1}, "who": {"type": "string", "minLength": 1}}}


def run_proposal(root: Path, wanted: str, settings: object, as_json: bool, stdout: TextIO, stderr: TextIO) -> ExitCode:
    """Show the proposal for one candidate and change nothing. A name that is no candidate exits 1.

    A model timeout or provider error stops the run with exit 2 and nothing on stdout.
    """
    usage = Usage()
    try:
        proposal = _proposal(root, wanted, settings, usage, stderr)
    except ApplyRefused as error:
        print(f"{error}", file=stderr)
        return ExitCode(error.code)
    except (HelperError, MissingKey) as error:
        print(f"Packages error: {str(error).rstrip('.')}.", file=stderr)
        return ExitCode.TOOL_ERROR
    except ModelStopped as error:
        print(f"Packages error: {str(error).rstrip('.')}. {usage.line()}", file=stderr)
        return ExitCode.TOOL_ERROR
    if as_json:
        print(json.dumps({"proposal": proposal, "usage": usage.as_json()}, indent=2), file=stdout)
    else:
        print("\n".join([*render_proposal(proposal), "", usage.line()]), file=stdout)
    return ExitCode.CLEAN


def _proposal(root: Path, wanted: str, settings: object, usage: Usage, stderr: TextIO) -> dict[str, object]:
    """Gather everything a developer needs to decide whether the module should be a package."""
    index, candidates, _ = find_packages(root, settings)
    scan = find_js_packages(root, settings, lambda message: print(message, file=stderr))
    facts = chosen([*candidates, *scan.candidates], wanted)
    unit = facts.unit
    python = unit.language == "python"
    if python:
        head = f"{unit.name}/__init__.py" if unit.directory else unit.name
        written = written_use(index.texts[head], module_tree(index, unit))
    else:
        written = scan.uses.get(unit.name)
    name, problem = _package_name(root, settings, index, scan, facts)
    answer = _asked(index.texts if python else scan.texts, facts, _model(settings, stderr, usage), stderr)
    short = unit.name.rsplit("/", 1)[-1]
    tests_move = any(is_test_path(path) for path in unit.files)
    return {"module": unit.name, "package": name, "language": unit.language,
            "purpose": written or answer.get("purpose") or NO_DESCRIPTION, "who": answer.get("who"),
            "public_names": sorted(facts.names),
            "dependencies": {"stdlib": sorted(facts.stdlib), "third_party": sorted(facts.third_party)},
            "used_by": sorted(facts.callers), "lines": facts.lines, "test_files": facts.tests,
            "tests_move": tests_move, "problem": problem,
            "command": f"seams apply --package {short if unit.directory else short.rsplit('.', 1)[0]}"
                       + ("" if tests_move else " --no-tests-ok")}


def _package_name(root: Path, settings: object, index: object, scan: PackageScan,
                  facts: Facts) -> tuple[str | None, str | None]:
    """Return the name apply would give the package, or why apply would refuse to make it."""
    try:
        if facts.unit.language == "python":
            return python_spec(root, settings, index, facts).dist, None
        return js_package_spec(root, scan, facts).dist, None
    except ApplyRefused as error:
        return None, str(error).removesuffix("Nothing was changed.").strip()


def _asked(texts: dict[str, str], facts: Facts, model: Model | None, stderr: TextIO) -> dict[str, str]:
    """Ask the model what the package is for and who would install it, or return nothing when it cannot say.

    An answer unusable twice is reported and left out. A timeout or provider error raises ModelStopped.
    """
    if model is None:
        return {}
    unit = facts.unit
    source = "\n\n".join(texts[path] for path in unit.files if path in texts)
    prompt = (f"The module {unit.name} could become a package of its own. Work only from its source.\n"
              "purpose is one line of at most 110 characters that says what the package does.\n"
              "who is one line of at most 110 characters that names the developers outside this project who would "
              "install it and what they are building. Start it with the people, as in 'Developers building ...'.\n"
              f"Other code calls {', '.join(sorted(facts.names))}.\n"
              'Return JSON {"purpose": "the line", "who": "the line"}.\nSOURCE\n'
              + outline(source, unit.language == "python", PROMPT_SOURCE_LIMIT))
    forecast.before([Ask(len(prompt), 70)], OneModel(model))
    try:
        answer = ask_json(model, [{"role": "user", "content": prompt}], schema={"type": "object"},
                          max_tokens=ANSWER_MAX_TOKENS, expect=ANSWER_SCHEMA, check=_one_line_each)
    except UnusableAnswer as error:
        print(f"The model's answer about {unit.name} was not usable. {error.error}", file=stderr)
        return {}
    except MissingKey:
        raise
    except (ModelError, OSError) as error:
        raise ModelStopped("plan", model, f"the request to describe {unit.name}", error) from error
    return {key: line for key in ("purpose", "who") if (line := model_use(str(answer[key])))}


def _one_line_each(answer: dict[str, object]) -> str | None:
    """Return the error when either value is not one line."""
    for key in ("purpose", "who"):
        value = str(answer[key]).strip()
        if not value or "\n" in value:
            return f'The "{key}" value must be one line.'
    return None


def render_proposal(proposal: dict[str, object]) -> list[str]:
    """Write the proposal as plain terminal lines, ending with the command that would make the package."""
    needs = proposal["dependencies"]
    callers = proposal["used_by"]
    shown = ", ".join(callers[:SHOWN_CALLERS])
    if len(callers) > SHOWN_CALLERS:
        shown += f" and {len(callers) - SHOWN_CALLERS} more"
    tests = proposal["test_files"]
    builtin = "Standard library" if proposal["language"] == "python" else "Node built-ins"
    lines = [f"Package proposal. {proposal['package'] or proposal['module']}", "",
             f"  Purpose: {proposal['purpose']}",
             f"  Who it's for: {proposal['who'] or NO_AUDIENCE}",
             f"  Exports: {', '.join(proposal['public_names'])}",
             f"  Dependencies: {', '.join(needs['third_party']) or 'none'}",
             f"  {builtin}: {', '.join(needs['stdlib']) or 'none'}",
             f"  From: {proposal['module']} ({proposal['lines']} lines)",
             f"  Used here by: {shown}",
             f"  Tests that cover it: {', '.join(tests) or 'none'}", ""]
    if proposal["problem"]:
        return [*lines, f"Seams cannot make this package yet. {proposal['problem']}"]
    lines += ["Nothing was changed. To make it a package, run", f"  {proposal['command']}"]
    if not proposal["tests_move"]:
        lines.append("No tests move into the package, which is why --no-tests-ok is there. Your own tests still run.")
    return lines
