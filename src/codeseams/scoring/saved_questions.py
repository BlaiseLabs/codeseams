"""Save the written questions and today's guesses in .seams, and read them back while they still match the code."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from codeseams.model_rules.key_guard import scrub
from codeseams.model_rules.model_names import read_back
from codeseams.scoring.score import SourceFile, mark_split
from codeseams.source_files import is_test_path

QUESTIONS_FILE = Path(".seams") / "questions.json"
GUESSES_FILE = Path(".seams") / "guesses.json"
VERSION = 1


def save_questions(
    root: Path, questions: list[dict[str, Any]], seed: int, models: list[dict[str, str]] | None = None,
) -> Path:
    """Write every question with the seed that drew them and the model that wrote them, so later runs reuse them.

    Each question carries held_out true or false, so the split is saved with the questions and later runs keep it.
    held_out_count repeats how many are held out, for people reading the file.
    """
    path = root / QUESTIONS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    marked = mark_split(questions, seed)
    saved = {"version": VERSION, "seed": seed, "models": models or [],
             "held_out_count": sum(question["held_out"] for question in marked), "questions": marked}
    path.write_text(scrub(json.dumps(saved, indent=2)) + "\n")
    return path


def questions_model(root: Path) -> dict[str, str]:
    """Name the model that wrote the saved questions, as the file recorded it, or unknown for an older file."""
    try:
        saved = json.loads((root / QUESTIONS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = None
    return read_back(saved, "plan")


def load_questions(root: Path, files: list[SourceFile], seed: int) -> list[dict[str, Any]] | None:
    """Return the saved questions with their split, or None when there are none for this seed or the code they name has gone.

    A file whose questions carry held_out marks must hold at least one held-out question.
    """
    try:
        saved = json.loads((root / QUESTIONS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(saved, dict) or saved.get("version") != VERSION or saved.get("seed") != seed:
        return None
    questions = saved.get("questions")
    if not isinstance(questions, list) or not questions:
        return None
    definitions = {file.path: set(file.definitions) for file in files}
    if not all(_still_true(question, definitions) for question in questions):
        return None
    marks = [question.get("held_out") for question in questions]
    if any(mark is not None for mark in marks) and not (all(isinstance(m, bool) for m in marks) and any(marks)):
        return None
    return questions


def saved_in_tests(root: Path, files: list[SourceFile]) -> int:
    """Count the saved questions whose answer file is a test file the score now leaves out.

    A score made before tests were left out could anchor questions in them, and those questions are written again.
    """
    try:
        saved = json.loads((root / QUESTIONS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    questions = saved.get("questions") if isinstance(saved, dict) else None
    if not isinstance(questions, list):
        return 0
    seen = {file.path for file in files}
    anchors = [question.get("answer_file") for question in questions if isinstance(question, dict)]
    return sum(isinstance(path, str) and path not in seen and is_test_path(Path(path)) for path in anchors)


def _still_true(question: object, definitions: dict[str, set[str]]) -> bool:
    """Say whether a saved question is well formed and its definition is still in its file."""
    if not isinstance(question, dict):
        return False
    if not all(isinstance(question.get(key), str) for key in ("id", "question", "answer_file", "definition")):
        return False
    return question["definition"] in definitions.get(question["answer_file"], set())


def save_guesses(root: Path, memory: dict[str, Any]) -> None:
    """Keep today's guesses and their keys, so later scores or predictions can skip matching calls."""
    if memory.get("key") or memory.get("score"):
        path = root / GUESSES_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(scrub(json.dumps({"version": VERSION, **memory}, indent=2)) + "\n")


def load_guesses(root: Path) -> dict[str, Any]:
    """Return saved score and prediction guesses, or an empty memory. Their keys decide if they still apply."""
    try:
        saved = json.loads((root / GUESSES_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(saved, dict) or saved.get("version") != VERSION:
        return {}
    return {"key": saved.get("key"), "results": saved.get("results"), "score": saved.get("score")}
