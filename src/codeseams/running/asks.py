"""List the model calls each command is about to make, so their size is known before any is sent."""

from __future__ import annotations

import ast
import json
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from codeseams.model_rules.forecast import Ask, text_tokens
from codeseams.source_files import is_js
from codeseams.split.reasons import SplitRefused

GROUP_WORDS = 55  # tokens for one group's name, file and one-sentence description
QUESTION_WORDS = 45  # tokens for one written question and the definition it is about
GUESS_WORDS = 22  # tokens for one guess, a short list of file numbers
QUESTION_CHARACTERS = 90  # a question's usual length, for prompts whose questions are not written yet
USABLE_QUESTIONS = 90  # of the 100 asked for, how many usually pass the checks
ROW_CHARACTERS = 70  # one definition's line in the prompt that sorts what the new files share


def split_asks(root: Path, report: dict[str, Any], levels: set[str]) -> list[Ask]:
    """The calls that sort one big file's methods and definitions into groups."""
    prompts = _js_prompts(root, report, bool(levels)) if is_js(report["file"]) else _python_prompts(root, report, levels)
    return [Ask(len(prompt), _sorted_answer(prompt)) for prompt in prompts]


def _js_prompts(root: Path, report: dict[str, Any], forced: bool) -> list[str]:
    """Take the prompts from the code that sends them, by giving it a model that only listens."""
    from codeseams.split.js_split import js_propose
    from codeseams.split.pieces import move_pieces

    heard: list[str] = []

    def listen(empty: dict[str, Any]) -> Callable[[str], dict[str, Any]]:
        return lambda prompt: heard.append(prompt) or empty

    js_propose(root, report, forced, listen({"parts": []}))
    if not report["commonjs"]:
        try:
            move_pieces(root, report, listen({"modules": []}), [])
        except SplitRefused:
            pass  # an empty answer moves nothing, which is the point
    return heard


def _python_prompts(root: Path, report: dict[str, Any], levels: set[str]) -> list[str]:
    from codeseams.split.propose import propose

    heard: list[str] = []
    if report.get("loose"):
        from codeseams.split.loose import loose_prompt

        return [loose_prompt(root, report["file"])]
    for item in report["classes"]:
        propose(root, report["file"], item["name"], levels, lambda prompt: heard.append(prompt) or '{"parts": []}')
    loose = [node.name for node in ast.parse((root / report["file"]).read_text(encoding="utf-8")).body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    if heard and loose:  # what the new files share is sorted by a second call, once it is known what they share
        heard.append("\n".join(f"- {name} (".ljust(ROW_CHARACTERS) for name in loose))
    return heard


def _sorted_answer(prompt: str) -> int:
    """An answer that sorts a list names every row once and describes a few groups."""
    names = [line[2:].split(" (")[0] for line in prompt.splitlines() if line.startswith("- ")]
    groups = min(8, max(2, len(names) // 12))
    return text_tokens(json.dumps(names)) + groups * GROUP_WORDS


def folder_ask(prompt: str, files: int) -> Ask:
    """The call that sorts one folder's files, which it names by number."""
    return Ask(len(prompt), files * 2 + max(2, files // 12) * GROUP_WORDS)


def name_asks(groups: Sequence[Sequence[Any]]) -> list[Ask]:
    """The call that names a plan's modules."""
    listed = sum(len(str(item.identifier)) + 4 for group in groups for item in group)
    return [Ask(400 + listed + 15 * len(groups), len(groups) * GROUP_WORDS)] if groups else []


def question_asks(files: list[Any], seed: int) -> list[Ask]:
    """The calls that write the questions, one per file drawn."""
    from codeseams.scoring.score import _pick_files, plan_prompt

    by_path = {file.path: file for file in files}
    drawn = Counter(file.path for file in _pick_files(files, seed, 100))
    return [Ask(len(plan_prompt(by_path[path], count)), count * QUESTION_WORDS) for path, count in drawn.items()]


def guess_asks(files: list[Any], count: int, batch: int = 1) -> list[Ask]:
    """The calls that guess where *count* questions are answered, *batch* to a call. Each carries the file list."""
    from codeseams.scoring.score import guess_prompt

    tree = len(guess_prompt({"question": ""}, files))
    sizes = [min(batch, count - start) for start in range(0, count, max(1, batch))]
    return [Ask(tree + size * QUESTION_CHARACTERS, size * GUESS_WORDS, "guess") for size in sizes]


def score_asks(files: list[Any], shown: list[Any], saved: list[Any] | None, seed: int, batch: int, planning: bool) -> list[Ask]:
    """The calls of one score. Saved questions are reused, so only guesses are left."""
    from codeseams.scoring.score import held_out_count, split_questions

    if saved is None:
        held = held_out_count(USABLE_QUESTIONS)
        counts, written = (held, USABLE_QUESTIONS - held), question_asks(files, seed)
    else:
        first, last = split_questions(saved, seed)
        counts, written = (len(last), len(first)), []
    return [*written, *guess_asks(shown, counts[0], batch), *(guess_asks(shown, counts[1], batch) if planning else [])]
