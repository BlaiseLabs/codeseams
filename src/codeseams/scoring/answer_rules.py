"""The checks a guess answer must pass, the unusable limit, and the stop when a model gives no answer at all."""

from __future__ import annotations

import json
import posixpath
from collections.abc import Sequence
from typing import Any

from codeseams.model_rules.model_names import safe_name
from codeseams.models import ModelError, ModelTimeout
from codeseams.models.answer_check import Check

# A guess names at least one file, each by its number in the prompt's list or by its listed path.
GUESS_SCHEMA: dict[str, Any] = {
    "type": "object", "required": ["files"],
    "properties": {"files": {"type": "array", "minItems": 1, "items": {"type": ["integer", "string"]}}},
}
UNUSABLE_LIMIT_PCT = 20


def too_many_unusable(unusable: int, total: int) -> bool:
    """Say whether more than 20% of a run's questions are unusable. 2 of 10 is fine and 3 of 10 is too many."""
    return unusable * 100 > total * UNUSABLE_LIMIT_PCT


def guess_check(paths: Sequence[str]) -> Check:
    """Return the check that every file a guess names is a listed file, by number or by path from the root."""
    listed = frozenset(paths)

    def check(answer: dict[str, Any]) -> str | None:
        for value in answer.get("files", []):
            problem = _path_problem(value, len(paths), listed)
            if problem:
                return problem
        return None

    return check


def number_of(value: Any) -> int | None:
    """Return the file number a guess value means, or None when it is not a number."""
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def relative_path(value: str) -> str:
    """Write a path the way Seams lists files, with forward slashes and no leading ./ part."""
    return posixpath.normpath(value.strip().replace("\\", "/"))


def _path_problem(value: Any, count: int, listed: frozenset[str]) -> str | None:
    """Say what is wrong with one named file, or None when it is a listed file."""
    number = number_of(value)
    if number is not None:
        return None if 1 <= number <= count else f"File number {number} is not in the list, which runs from 1 to {count}."
    path = relative_path(value)
    if path in listed:
        return None
    if path.startswith(("/", "../")) or path == ".." or (len(path) > 1 and path[1] == ":"):
        return f"The path {json.dumps(value)} is not inside the repository."
    return f"The file {json.dumps(value)} does not exist in the repository's file list."


def shown_name(model: Any) -> str:
    """Name a model as the call summary does, such as ollama/gemma3:4b, or by its own name when it has no label."""
    return getattr(model, "label", "") or safe_name(getattr(model, "name", ""))


class ModelStopped(ModelError):
    """A model gave no answer at all, a timeout or a provider error, so the run stops. It is never a pass."""

    def __init__(self, step: str, model: Any, question: str, error: Exception) -> None:
        self.kind = "timeout" if isinstance(error, ModelTimeout) else "provider error"
        self.model, self.question = shown_name(model), question
        detail = str(error).strip().rstrip(".") or type(error).__name__
        super().__init__(f"The {step} model {self.model} gave no answer to {question}, a {self.kind}. "
                         f"{detail[0].upper()}{detail[1:]}. The run stopped, because a model that does not answer "
                         "is never a pass")
