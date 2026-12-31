"""Run seams packages and show a card for each module that could stand alone."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TextIO

from codeseams.model_rules import forecast, model_names
from codeseams.scoring.answer_rules import ModelStopped
from codeseams.exits import ExitCode
from codeseams.model_rules.forecast import Ask, OneModel
from codeseams.models import MissingKey, Model, ModelError, UnusableAnswer, ask_json
from codeseams.models import load as load_model
from codeseams.packaging.package_groups import Group, all_groups
from codeseams.packaging.package_js import PackageScan, find_js_packages
from codeseams.package_map.package_map import PackageMapError
from codeseams.package_map.package_map_file import MAP_FILE, map_entries, render_map, write_map
from codeseams.package_map.package_text import NO_DESCRIPTION, model_use, written_use
from codeseams.packaging.packages import Facts, by_lines, find_packages, merge_target, module_tree
from codeseams.model_rules.prices import price_for
from codeseams.scoring.source_outline import outline
from codeseams.model_rules.usage import Counted, Usage

PROMPT_SOURCE_LIMIT = 6_000
_STDLIB_LABEL = {"python": "Standard library", "javascript": "Node built-ins"}
USE_MAX_TOKENS = 100
FULL_CARDS = 6
USE_WORDS = 35  # tokens a one-line answer should take
# A use answer is {"use": "one line"}.
USE_SCHEMA: dict[str, object] = {"type": "object", "required": ["use"],
                                 "properties": {"use": {"type": "string", "minLength": 1}}}


def run_packages(root: Path, settings: object, as_json: bool, stdout: TextIO, stderr: TextIO) -> ExitCode:
    """List the candidates and merge suggestions. Finding none is still a clean run.

    A model timeout or provider error stops the run with exit 2 and nothing on stdout.
    """
    found = _find(root, settings, stderr)
    for path in found.skipped:
        print(f"Skipped {path} because it does not parse.", file=stderr)
    usage = Usage()
    asked = _Asked(_model(settings, stderr, usage), usage)
    try:
        if asked.model is not None:
            forecast.before([Ask(len(_use_prompt(found.texts, item, sorted(item.names))), USE_WORDS)
                             for item in found.candidates if not found.uses.get(item.unit.name)], OneModel(asked.model))
        cards = [_card(found, item, asked) for item in found.candidates]
    except MissingKey as error:
        print(f"Model error: {error}.", file=stderr)
        return ExitCode.TOOL_ERROR
    except ModelStopped as error:
        print(f"Packages error: {str(error).rstrip('.')}. {usage.line()}", file=stderr)
        return ExitCode.TOOL_ERROR
    suggestions = [_suggestion(item) for item in found.merges]
    known = {item.unit.name for item in found.candidates}
    groups = [item for item in found.groups if item.folder not in known or item.moves]
    if as_json:
        report = {"candidates": cards, "groups": [item.as_json() for item in groups], "merge_suggestions": suggestions, "skipped": found.skipped,
                  "unusable": asked.unusable, "usage": usage.as_json()}
        print(json.dumps(report, indent=2), file=stdout)
    else:
        print("\n".join(render(cards, suggestions, usage, asked.unusable, groups)), file=stdout)
    return ExitCode.CLEAN


class _Asked:
    """The plan model, if any, the run's call count, and each module whose use answer stayed unusable."""

    def __init__(self, model: Model | None, usage: Usage) -> None:
        """Start with no unusable answers."""
        self.model, self.usage = model, usage
        self.unusable: list[dict[str, str]] = []


def _find(root: Path, settings: object, stderr: TextIO) -> PackageScan:
    """Find the Python and the JS or TS candidates together, each list sorted by lines from most to fewest."""
    index, candidates, merges = find_packages(root, settings)
    found = find_js_packages(root, settings, lambda message: print(message, file=stderr))
    texts = {**index.texts, **found.texts}
    uses = {**found.uses}
    for item in candidates:
        head = f"{item.unit.name}/__init__.py" if item.unit.directory else item.unit.name
        uses[item.unit.name] = written_use(index.texts[head], module_tree(index, item.unit))
    groups = all_groups(index, found)
    return PackageScan(by_lines([*candidates, *found.candidates]), by_lines([*merges, *found.merges]),
                  sorted([*index.skipped, *found.skipped]), texts, uses, groups=groups)


def run_package_map(root: Path, write: bool, as_json: bool, stdout: TextIO, stderr: TextIO) -> ExitCode:
    """Show the package map, or write it to PACKAGES.md. No model is called."""
    try:
        done = write_map(root) if write else None
        entries = done.entries if done else map_entries(root)
    except PackageMapError as error:
        print(f"{error}", file=stderr)
        return ExitCode.TOOL_ERROR
    if as_json:
        report = {"file": MAP_FILE, "packages": entries, "written": bool(done and done.written),
                  "changed": bool(done and done.changed)}
        print(json.dumps(report, indent=2), file=stdout)
    elif not entries:
        print(f"No workspace packages, so there is no package map{' to write' if write else ''}.", file=stdout)
    elif done:
        count = f"{len(entries)} package{'s' if len(entries) != 1 else ''}"
        print(f"Wrote {MAP_FILE} with {count}." if done.changed else f"{MAP_FILE} is up to date with {count}.",
              file=stdout)
    else:
        print(render_map(entries), end="", file=stdout)
    return ExitCode.CLEAN


def _model(settings: object, stderr: TextIO, usage: Usage) -> Model | None:
    """Load the plan model when one is set, counting every call. A model that cannot load gives no descriptions."""
    configured = dict(settings.model_for("plan"))
    if not configured:
        return None
    try:
        model = Counted(load_model(configured), usage, price_for(configured, settings.get("prices")))
    except (ModelError, ValueError, TypeError) as error:
        print(f"Model error: {error}. Modules with no docstring show no description.", file=stderr)
        return None
    model.label = model_names.label(configured)
    return model


def _card(found: PackageScan, facts: Facts, asked: _Asked) -> dict[str, object]:
    """Build one candidate card."""
    unit = facts.unit
    names = sorted(facts.names)
    use = found.uses.get(unit.name) or _asked_use(found.texts, facts, names, asked) or NO_DESCRIPTION
    return {"name": unit.name, "language": unit.language, "use": use, "public_names": names,
            "dependencies": {"stdlib": sorted(facts.stdlib), "third_party": sorted(facts.third_party)},
            "lines": facts.lines, "tests": len(facts.tests), "test_files": facts.tests}


def _asked_use(texts: dict[str, str], facts: Facts, names: list[str], asked: _Asked) -> str | None:
    """Ask the model for one line on when to use the module, checked and retried once with the error.

    An answer unusable both times gives None and is listed with its last error. A timeout or provider error
    raises ModelStopped, so it is never a pass.
    """
    if asked.model is None:
        return None
    name, prompt = facts.unit.name, _use_prompt(texts, facts, names)
    try:
        answer = ask_json(asked.model, [{"role": "user", "content": prompt}], schema={"type": "object"},
                          max_tokens=USE_MAX_TOKENS, expect=USE_SCHEMA, check=_one_line)
    except UnusableAnswer as error:
        asked.unusable.append({"id": name, "error": error.error})
        return None
    except MissingKey:
        raise
    except (ModelError, OSError) as error:
        raise ModelStopped("plan", asked.model, f"the request to describe {name}", error) from error
    return model_use(answer["use"])


def _use_prompt(texts: dict[str, str], facts: Facts, names: list[str]) -> str:
    """Write the request for one line on when to use a module."""
    source = "\n\n".join(texts[path] for path in facts.unit.files if path in texts)
    return (f"In one line of at most 120 characters, say when a developer would use the module {facts.unit.name}. "
            f"Other code calls {', '.join(names)}. "
            'Return JSON {"use": "the line"}.\nSOURCE\n'
            + outline(source, facts.unit.language == "python", PROMPT_SOURCE_LIMIT))


def _one_line(answer: dict[str, object]) -> str | None:
    """Return the error when the use is not one line."""
    use = str(answer["use"]).strip()
    return None if use and "\n" not in use else 'The "use" value must be one line.'


def _suggestion(facts: Facts) -> dict[str, object]:
    """Build one merge suggestion for a module with more than one public name per 10 lines."""
    target, used = merge_target(facts)
    return {"name": facts.unit.name, "lines": facts.lines, "public_names": sorted(facts.names),
            "merge_into": target, "names_used": used}


def render(cards: list[dict[str, object]], suggestions: list[dict[str, object]], usage: Usage,
           unusable: list[dict[str, str]] | None = None, groups: list[Group] | None = None) -> list[str]:
    """Write the cards, the merge suggestions, any unusable answers and the model use as plain terminal lines."""
    grouped = {path for item in groups or [] for path in [*item.files, item.folder]}
    shown = [card for card in cards if card["name"] not in grouped]
    lines = [*_group_lines(groups or []), *([""] if groups and shown else []), *(_card_lines(shown) if shown or not groups else [])]
    if suggestions:
        lines += ["", "Too thin to stand alone. Merge these into the module that uses them most."]
    for item in suggestions:
        count = len(item["public_names"])
        lines.append(f"  {item['name']} has {item['lines']} lines and {count} public names. Merge it into "
                     f"{item['merge_into']}, which uses {item['names_used']} of them.")
    if unusable:
        lines += ["", f"Unusable answers: {len(unusable)}. Each module with one shows no description."]
        lines += [f"  {item['id']}. {item['error']}" for item in unusable]
    if cards:
        lines += ["", "For the full proposal of one, with who it is for, run seams packages NAME."]
    lines += ["", usage.line()]
    return lines


def _group_lines(groups: list[Group]) -> list[str]:
    """Write the packages that are spread over files, with what has to move before each could be one."""
    if not groups:
        return []
    count = len(groups)
    lines = [f"{count} part{'s' * (count != 1)} of the code could be {'packages' if count != 1 else 'a package'} once {'their' if count != 1 else 'its'} files sit together."]
    for item in groups:
        moving = sum(map(len, item.moves.values()))
        lines += ["", f"{item.folder} ({item.lines:,} lines in {len(item.files)} files)",
                  f"  To move first: {moving} file{'s' * (moving != 1)}" if moving else "  Its files already sit together.",
                  f"  Used by {item.used_by} other file{'s' * (item.used_by != 1)}, through {len(item.names)} name{'s' * (len(item.names) != 1)}",
                  f"  Third-party: {', '.join(item.third_party) or 'none'}"]
        if item.needs:
            lines.append(f"  Needs {' and '.join(item.needs)}, so make {'those' if len(item.needs) > 1 else 'that'} a package first.")
    return [*lines, "", "To see the moves, run seams folders --packages. Add --move to make them.",
            "Then seams apply --package NAME --bundled makes one a package that your main package still carries."]


def _card_lines(cards: list[dict[str, object]]) -> list[str]:
    """Write one block per candidate card, and one line for each after the first few."""
    if not cards:
        return ["No module could stand alone as a package."]
    count = len(cards)
    lines = [f"{count} module{'s' if count != 1 else ''} could stand alone as {'packages' if count != 1 else 'a package'}."]
    for card in cards[:FULL_CARDS]:
        needs = card["dependencies"]
        tests = card["test_files"]
        lines += ["", f"{card['name']} ({card['lines']} lines)",
                  f"  Use: {card['use']}",
                  f"  Public names: {', '.join(card['public_names'])}",
                  f"  {_STDLIB_LABEL.get(card['language'], 'Standard library')}: {', '.join(needs['stdlib']) or 'none'}",
                  f"  Third-party: {', '.join(needs['third_party']) or 'none'}",
                  f"  Tests: {card['tests']}" + (f" ({', '.join(tests)})" if tests else "")]
    if len(cards) > FULL_CARDS:
        lines += ["", "Smaller ones.", *(f"  {card['name']} ({card['lines']} lines). {card['use']}" for card in cards[FULL_CARDS:])]
    return lines
