"""Have the model name and describe planned modules, and suggest clear names for vague ones."""

from __future__ import annotations

import json
import keyword
import re
from collections.abc import Iterable, Sequence
from typing import Any

from codeseams.models import MissingKey, Model, ModelError, UnusableAnswer, ask_json
from codeseams.models.answer_check import Check
from codeseams.planning.vague_names import JS_RESERVED, is_vague, suggest_name
from codeseams.scoring.answer_rules import ModelStopped

_MODULE_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")
# A naming answer is {"modules": [{...}, ...]} with one object per module, in order.
LABELS_SCHEMA: dict[str, Any] = {
    "type": "object", "required": ["modules"],
    "properties": {"modules": {"type": "array", "minItems": 1, "items": {"type": "object"}}},
}
# A renaming answer is {"names": {"old name": "new name"}}.
NAMES_SCHEMA: dict[str, Any] = {"type": "object", "required": ["names"], "properties": {"names": {"type": "object"}}}
_UNNAMED = "Modules are unnamed and have empty purposes."


def label_groups(groups: Sequence[Sequence[Any]], model: Model | None) -> tuple[list[dict[str, Any]], str]:
    """Ask a model only for labels, never for membership or placement."""
    if model is None or not groups:
        return [{} for _ in groups], "No model is configured. Modules are unnamed and have empty purposes."
    inventory = [{"members": [item.identifier for item in group]} for group in groups]
    prompt = (
        "Name and describe these fixed modules. Do not add, remove, or move members. "
        "Return JSON with modules, in the same order. Each has name and purpose only. "
        "A purpose is one sentence of at most 200 characters.\n" + str(inventory)
    )
    try:
        answer = ask_json(model, [{"role": "user", "content": prompt}], schema={"type": "object"},
                          expect=LABELS_SCHEMA, check=_count_check(len(groups)))
    except UnusableAnswer as error:
        status = f"The plan model gave no usable names after {error.calls} calls. {error.error} {_UNNAMED}"
        return [{} for _ in groups], status
    except MissingKey:
        raise
    except ModelError as error:
        raise ModelStopped("plan", model, "the request to name the modules", error) from error
    values = answer["modules"]
    return values, "The model named and described the modules."


def _count_check(count: int) -> Check:
    """Return the check that a naming answer holds one label for each module."""

    def check(answer: dict[str, Any]) -> str | None:
        given = len(answer["modules"])
        return None if given == count else \
            f'The "modules" list must hold {count} items, one for each module in order, but it holds {given}.'

    return check


def valid_label(value: object, fallback: str, used: set[str]) -> tuple[str, str]:
    """Validate a model label and use deterministic safe fallbacks."""
    value = value if isinstance(value, dict) else {}
    candidate = value.get("name")
    name = candidate if isinstance(candidate, str) and valid_name(candidate) and candidate not in used else fallback
    while name in used:
        name += "_"
    purpose = value.get("purpose")
    if not isinstance(purpose, str) or not valid_purpose(purpose):
        purpose = ""
    return name, purpose


def valid_name(name: str) -> bool:
    """Accept names usable by both Python and JavaScript module systems."""
    return bool(_MODULE_NAME.fullmatch(name)) and not keyword.iskeyword(name) and name not in JS_RESERVED


def valid_purpose(purpose: str) -> bool:
    """Require one short, visible sentence from model output."""
    return len(purpose) <= 200 and "\n" not in purpose and bool(re.fullmatch(r"[^.!?]+[.!?]", purpose.strip()))


def suggest_names(modules: list[dict[str, Any]], words: Iterable[str], model: Model | None) -> dict[str, str]:
    """Return a clear name for each vague module, keyed by its name.

    With a model, one call asks for every vague module's new name, and each answer is kept when it is a valid
    module name, is not vague and is not taken. Every other suggestion is built from the purpose line.
    """
    listed = frozenset(word.lower() for word in words)
    vague = [module for module in modules if is_vague(module["name"], listed)]
    taken = {module["name"] for module in modules}
    asked = _ask_names(vague, sorted(listed), model) if vague and model is not None else {}
    result = {}
    for module in vague:
        for candidate in (asked.get(module["name"]), suggest_name(module["purpose"], listed)):
            if isinstance(candidate, str) and valid_name(candidate) and not is_vague(candidate, listed) \
                    and candidate not in taken:
                result[module["name"]] = candidate
                taken.add(candidate)
                break
    return result


def _ask_names(vague: list[dict[str, Any]], words: list[str], model: Model) -> dict[str, object]:
    """Ask the model for a clear name for each vague module, checked and retried once.

    An answer unusable both times gives no names, so names come from the purpose lines. A timeout or provider
    error stops the run.
    """
    listing = "\n".join(f"- {module['name']}: {module['purpose']}" for module in vague)
    prompt = (
        "These module names are vague. For each one, give a short lower_snake_case name that says what the module "
        "does, from its purpose. Do not use these words: " + ", ".join(words) + ". "
        'Return JSON {"names": {"old name": "new name"}}.\n' + listing
    )
    try:
        answer = ask_json(model, [{"role": "user", "content": prompt}], schema={"type": "object"},
                          expect=NAMES_SCHEMA, check=_names_check([module["name"] for module in vague]))
    except UnusableAnswer:
        return {}
    except MissingKey:
        raise
    except ModelError as error:
        raise ModelStopped("plan", model, "the request to rename the vague modules", error) from error
    return answer["names"]


def _names_check(old_names: list[str]) -> Check:
    """Return the check that a renaming answer gives a text name for every vague module."""

    def check(answer: dict[str, Any]) -> str | None:
        for old in old_names:
            if not isinstance(answer["names"].get(old), str):
                return f'The "names" value has no new name for the module {json.dumps(old)}.'
        return None

    return check
