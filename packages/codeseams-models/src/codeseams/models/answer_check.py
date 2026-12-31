"""Check one model answer: not empty, a JSON object, the expected shape, and any caller check such as paths."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

EMPTY = "The answer was empty."
NOT_JSON = "The answer is not a JSON object."
_TYPES: dict[str, Callable[[Any], bool]] = {
    "object": lambda value: isinstance(value, dict),
    "array": lambda value: isinstance(value, list),
    "string": lambda value: isinstance(value, str),
    "integer": lambda value: isinstance(value, int) and not isinstance(value, bool),
    "number": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool),
    "boolean": lambda value: isinstance(value, bool),
}
_TYPE_WORDS = {"object": "a JSON object", "array": "a list", "string": "text", "integer": "a whole number",
               "number": "a number", "boolean": "true or false"}

Check = Callable[[dict[str, Any]], "str | None"]


def checked_answer(
    answer: object, expect: dict[str, Any] | None, check: Check | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Return the answer's JSON object and None, or None and the exact check error."""
    if not isinstance(answer, str) or not answer.strip():
        return None, EMPTY
    try:
        value = first_object(answer)
    except ValueError:
        return None, NOT_JSON
    problem = schema_error(value, expect) if expect else None
    if problem is None and check is not None:
        problem = check(value)
    return (None, problem) if problem else (value, None)


def retry_message(error: str) -> str:
    """Write the follow-up that carries the exact check error. The original question stays above it."""
    return f"Your answer failed a check. {error} Answer the question above again with only the JSON it asks for."


def first_object(answer: str) -> dict[str, Any]:
    """Decode the first object in prose, fences, or a plain answer."""
    decoder = json.JSONDecoder()
    for index, character in enumerate(answer):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(answer[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("no JSON object in model answer")


def schema_error(value: Any, schema: dict[str, Any], where: str = "The answer") -> str | None:
    """Return the first way *value* breaks a small JSON schema, or None.

    It knows type, required, properties, items, minItems and minLength, which is all Seams asks for.
    """
    kinds = schema.get("type")
    kinds = [kinds] if isinstance(kinds, str) else kinds
    if kinds and not any(_TYPES[kind](value) for kind in kinds):
        return f"{where} must be {' or '.join(_TYPE_WORDS[kind] for kind in kinds)}."
    if isinstance(value, dict):
        return _object_error(value, schema, where)
    if isinstance(value, list):
        return _list_error(value, schema, where)
    if isinstance(value, str) and len(value.strip()) < schema.get("minLength", 0):
        return f"{where} must not be empty."
    return None


def _object_error(value: dict[str, Any], schema: dict[str, Any], where: str) -> str | None:
    """Check required keys, then each known property."""
    for key in schema.get("required", ()):
        if key not in value:
            return f"{where} has no {json.dumps(key)} key."
    for key, rule in schema.get("properties", {}).items():
        if key in value:
            problem = schema_error(value[key], rule, f"The {json.dumps(key)} value")
            if problem:
                return problem
    return None


def _list_error(value: list[Any], schema: dict[str, Any], where: str) -> str | None:
    """Check the list length, then each item."""
    least = schema.get("minItems", 0)
    if len(value) < least:
        return f"{where} must hold at least {least} {'item' if least == 1 else 'items'}."
    rule = schema.get("items")
    for number, item in enumerate(value, 1):
        problem = schema_error(item, rule, f"Item {number} of {where[0].lower()}{where[1:]}") if rule else None
        if problem:
            return problem
    return None
