"""Ask models where a newcomer would look, then calculate the guessing score."""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import random
import re
import statistics
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from codeseams.scoring.answer_rules import (
    GUESS_SCHEMA,
    ModelStopped,
    guess_check,
    number_of,
    relative_path,
    too_many_unusable,
)
from codeseams.model_rules.model_calls import in_order, workers_of
from codeseams.model_rules.model_names import safe_name
from codeseams.models import MissingKey, Model, ModelError, UnusableAnswer, ask_json
from codeseams.scoring.score_sources import ScoreError, SourceFile, source_files
from codeseams.scoring.screens import PATIENCE, screens_read
from codeseams.source_files import is_js
from codeseams.scoring.source_outline import outline

__all__ = ["ScoreError", "SourceFile", "TooManyUnusable", "held_out_count", "mark_split", "score_project",
           "source_files", "split_questions", "write_questions"]

PLAN_SOURCE_LIMIT = 12_000  # characters of one file's source in a question-writing prompt
PLAN_NAMES_LIMIT = 4_000  # characters of definition names in the same prompt
PLAN_TOKENS_BASE = 200
PLAN_TOKENS_PER_QUESTION = 80
REWRITE_MAX_TOKENS = 200
GUESS_FILE_LIMIT = 10
HELD_OUT_PERCENT = 30
HELD_OUT_MINIMUM = 10
GUESS_MAX_TOKENS = 300
GUESS_BATCH_SIZE = 5
QUESTIONS_SCHEMA = {
    "type": "object", "required": ["questions"],
    "properties": {"questions": {"type": "array", "minItems": 1, "items": {
        "type": "object", "required": ["question", "definition"],
        "properties": {"question": {"type": "string", "minLength": 1}, "definition": {"type": "string"}}}}},
}
REWRITE_SCHEMA = {"type": "object", "required": ["question"],
                  "properties": {"question": {"type": "string", "minLength": 1}}}


class TooManyUnusable(ScoreError):
    """More than 20% of the answers were unusable after the retry. *unusable* lists each guess id and last error."""

    def __init__(self, message: str, unusable: list[dict[str, str]]) -> None:
        super().__init__(message)
        self.unusable = unusable


def score_project(
    root: Path, plan_model: Model | None, guess_model: Model, seed: int = 0,
    warn: Callable[[str], None] | None = None, purpose_lines: bool = True, questions: Callable[[list[SourceFile]], list[dict[str, Any]]] | None = None,
    score_planning: bool = True, include_tests: bool = False, guess_memory: dict[str, Any] | None = None,
    guess_batch_size: int = 1, before: Callable[[list[SourceFile], list[SourceFile]], None] | None = None,
) -> dict[str, Any]:
    """Score the held-out questions for one project, and the planning questions apart. *warn* hears about files left out.

    *questions* returns the questions for the files, saved ones or new ones, and by default the plan model writes
    them. With *purpose_lines* off the guesser sees file paths alone. With *score_planning* off only the held-out
    questions are guessed. Test files are left out of the questions, the guess tree and the line totals unless
    *include_tests* is set. *before* hears the files, and the files as the guesser sees them, before any model call.
    """
    files = source_files(root, warn, include_tests)
    shown = files if purpose_lines else without_purposes(files)
    if before is not None:
        before(files, shown)
    if questions is None:
        if plan_model is None:
            raise ValueError("score_project needs a plan model or a question source")
        written = write_questions(files, plan_model, seed)
    else:
        written = questions(files)
    planning, held_out = split_questions(written, seed)
    memory_key = score_guesses_key(guess_model.name, shown, written, score_planning)
    saved = _saved_score_guesses(guess_memory, memory_key, held_out, planning, score_planning)
    if saved is None:
        results = guess_all(guess_model, held_out, shown, guess_batch_size)
        planning_results = guess_all(guess_model, planning, shown, guess_batch_size) if score_planning and planning else None
        if guess_memory is not None:
            guess_memory["score"] = {"key": memory_key, "held_out": results, "planning": planning_results}
    else:
        results, planning_results = saved
    return _report(results, planning_results, guess_model.name, len(written))


def scored_before(memory: dict[str, Any] | None, guess_model: Model, shown: list[SourceFile], questions: list[dict[str, Any]],
                  seed: int, score_planning: bool) -> bool:
    """Say whether every guess of this exact score is saved, so it needs no model."""
    planning, held_out = split_questions(questions, seed)
    key = score_guesses_key(guess_model.name, shown, questions, score_planning)
    return _saved_score_guesses(memory, key, held_out, planning, score_planning) is not None


def score_guesses_key(
    model_name: str, files: list[SourceFile], questions: list[dict[str, Any]], score_planning: bool,
) -> str:
    """Return a digest of the score inputs whose answers can safely be reused by a later score."""
    inputs = [
        model_name,
        [[file.path, file.lines, file.purpose] for file in files],
        [[item.get("id"), item.get("question"), item.get("answer_file"), item.get("definition")] for item in questions],
        score_planning,
    ]
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def _saved_score_guesses(
    memory: dict[str, Any] | None, key: str, held_out: list[dict[str, Any]],
    planning: list[dict[str, Any]], score_planning: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | None] | None:
    """Return complete saved score guesses only when they answer this exact score input."""
    saved = memory.get("score") if memory is not None else None
    if not isinstance(saved, dict) or saved.get("key") != key:
        return None
    old_held_out, old_planning = saved.get("held_out"), saved.get("planning")
    if not _results_fit(old_held_out, held_out):
        return None
    if not score_planning:
        return old_held_out, None
    if planning and not _results_fit(old_planning, planning):
        return None
    if not planning and old_planning is not None:
        return None
    return old_held_out, old_planning


def _results_fit(results: Any, questions: list[dict[str, Any]]) -> bool:
    """Say whether cached results are complete answers for the questions in their saved order."""
    if not isinstance(results, list) or len(results) != len(questions):
        return False
    return all(
        isinstance(result, dict) and result.get("id") == question.get("id")
        and (result.get("unusable") is True or (isinstance(result.get("lines_read"), int)
                                                 and isinstance(result.get("screens_quick"), int)))
        for result, question in zip(results, questions)
    )


def write_questions(files: list[SourceFile], plan_model: Model, seed: int) -> list[dict[str, Any]]:
    """Have the plan model write the usable questions, each with an id, its answer file and its definition."""
    # Thirty scored questions are the target.  They are a 30 percent holdout,
    # so write one hundred before keeping the seeded share aside.
    candidates = _pick_files(files, seed, 100)
    planned = _plan_questions(plan_model, candidates)
    questions = _usable_questions(planned, files, candidates, plan_model)
    if len(questions) < 10:
        raise ScoreError(f"only {len(questions)} usable questions were written, need at least 10")
    return [{"id": f"q{index}", **question} for index, question in enumerate(questions, 1)]


def split_questions(
    questions: list[dict[str, Any]], seed: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return the planning questions and the held-out ones.

    Questions that carry the saved held_out mark keep their saved side. Otherwise the seed shuffles them and the
    first held_out_count(N) are held out. A planning question with the same text as a held-out one, after
    lower-casing and collapsing spaces, is dropped from the planning side, so the two sets never share a question.
    """
    if questions and all(isinstance(question.get("held_out"), bool) for question in questions):
        held_out = [question for question in questions if question["held_out"]]
        rest = [question for question in questions if not question["held_out"]]
    else:
        shuffled = list(questions)
        random.Random(seed).shuffle(shuffled)
        count = held_out_count(len(shuffled))
        held_out, rest = shuffled[:count], shuffled[count:]
    texts = {normal_text(question["question"]) for question in held_out}
    planning = [question for question in rest if normal_text(question["question"]) not in texts]
    return planning, held_out


def held_out_count(total: int) -> int:
    """Hold out 30 percent of the questions, rounded half up, and at least 10, but never more than there are."""
    return min(total, max(HELD_OUT_MINIMUM, (total * HELD_OUT_PERCENT + 50) // 100))


def mark_split(questions: list[dict[str, Any]], seed: int) -> list[dict[str, Any]]:
    """Return the questions in their written order, each marked held_out true or false, so the split can be saved.

    A planning question dropped as a copy of a held-out one is marked false and dropped again when split.
    """
    _, held_out = split_questions(questions, seed)
    kept_aside = {id(question) for question in held_out}
    return [{**question, "held_out": id(question) in kept_aside} for question in questions]


def normal_text(text: str) -> str:
    """Lower-case a question and collapse its whitespace, so near copies compare equal."""
    return " ".join(text.lower().split())


def _pick_files(files: list[SourceFile], seed: int, count: int) -> list[SourceFile]:
    """Sample answer files in proportion to their size, with replacement."""
    usable = [file for file in files if file.lines and file.definitions]
    if not usable:
        return []
    randomizer = random.Random(seed)
    return randomizer.choices(usable, weights=[file.lines for file in usable], k=count)


def _plan_questions(model: Model, files: list[SourceFile]) -> list[dict[str, Any]]:
    """Ask the planning model for plain, anchored questions, one call per distinct drawn file.

    Each call carries only that file's source and asks for as many questions as times the file was drawn. A file
    whose answer is still unusable after the retry gives no questions, and more than 20% of them stops the run. A
    timeout or provider error stops it at once. Calls may run several at once, and their answers are read in the
    files' order, so the questions and the stop are the same as one at a time.
    """
    counts = Counter(file.path for file in files)
    by_path = {file.path: file for file in files}
    planned: list[dict[str, Any]] = []
    failed = 0
    paths = list(counts)
    with in_order(lambda path: _plan_file_questions(model, by_path[path], counts[path]), paths,
                  workers_of(model)) as answers:
        for path, answer in zip(paths, answers):
            try:
                planned.extend(answer.result())
            except UnusableAnswer as error:
                failed += 1
                if too_many_unusable(failed, len(counts)):
                    raise TooManyUnusable(f"The plan model gave no usable answer for {failed} of {len(counts)} "
                                          f"files, more than 20%. The last error was {error.error}", []) from error
            except MissingKey:
                raise
            except ModelError as error:
                raise ModelStopped("plan", model, f"the questions about {path}", error) from error
    return planned


def _plan_file_questions(model: Model, file: SourceFile, count: int) -> list[dict[str, Any]]:
    """Ask for count questions about one file, and anchor every answer in that file."""
    answer = ask_json(model, [{"role": "user", "content": plan_prompt(file, count)}], schema={"type": "object"},
                      max_tokens=PLAN_TOKENS_BASE + PLAN_TOKENS_PER_QUESTION * count, expect=QUESTIONS_SCHEMA)
    value = answer.get("questions", [])
    if not isinstance(value, list):
        return []
    return [{**item, "file": file.path} for item in value[:count] if isinstance(item, dict)]


def plan_prompt(file: SourceFile, count: int) -> str:
    """Write the question-writing prompt for one file. Long files are cut to definitions and docstrings."""
    plural = "question" if count == 1 else "questions"
    source = outline(file.text, file.path.lower().endswith(".py"), PLAN_SOURCE_LIMIT, file.outline_lines)
    return (
        f"Write {count} plain {plural} a newcomer to this codebase might ask, each answered by code in the source "
        "below. Describe behaviour in everyday words. Never mention a file name, a folder, or the name of a "
        'function, class or variable. Return only JSON like {"questions": [{"question": "...", "definition": '
        '"..."}]}. The definition is the name from DEFINITIONS whose code answers the question.'
        f"\nDEFINITIONS\n{_names_json(file.definitions)}\nSOURCE\n{source}"
    )


def _names_json(names: Iterable[str]) -> str:
    """List a file's definition names as JSON, keeping only as many as fit the prompt budget."""
    kept: list[str] = []
    size = 2
    for name in dict.fromkeys(names):
        size += len(json.dumps(name)) + 2
        if size > PLAN_NAMES_LIMIT:
            break
        kept.append(name)
    return json.dumps(kept)


def _usable_questions(
    planned: list[dict[str, Any]], files: list[SourceFile], candidates: list[SourceFile], model: Model,
) -> list[dict[str, Any]]:
    """Check anchors in code and rewrite one leaked question once. Rewrites may run several at once, in order."""
    anchored = _anchored(planned, files, candidates)
    leaked = [item["question"] for item in anchored if _leaks_name(item["question"], files)]
    result = []
    with in_order(lambda question: _rewrite_question(model, question, files), leaked, workers_of(model)) as rewrites:
        pending = iter(rewrites)
        for item in anchored:
            question = item["question"]
            if _leaks_name(question, files):
                question = next(pending).result()
            if question and not _leaks_name(question, files):
                result.append({"question": question, "answer_file": item["file"], "definition": item["definition"]})
    return result


def _anchored(
    planned: list[dict[str, Any]], files: list[SourceFile], candidates: list[SourceFile],
) -> list[dict[str, Any]]:
    """Keep the written questions whose definition sits in the drawn file they were written about."""
    by_path = {file.path: file for file in files}
    drawn_paths = {file.path for file in candidates}
    kept = []
    for item in planned:
        if not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in ("question", "file", "definition")):
            continue
        source = by_path.get(item["file"])
        if source is not None and source.path in drawn_paths and item["definition"] in source.definitions:
            kept.append(item)
    return kept


def _rewrite_question(model: Model, question: str, files: list[SourceFile]) -> str:
    """Give the planner its one permitted chance to remove code names."""
    forbidden = sorted({word.lower() for word in _name_pattern(_repo_names(files)).findall(question)})
    prompt = (
        f"Rewrite this as a plain newcomer question without these words: {json.dumps(forbidden)}. "
        f'Return only JSON like {{"question": "..."}}.\nQuestion: {question}'
    )
    try:
        answer = ask_json(model, [{"role": "user", "content": prompt}], schema={"type": "object"},
                          max_tokens=REWRITE_MAX_TOKENS, expect=REWRITE_SCHEMA)
    except UnusableAnswer:
        return ""
    except MissingKey:
        raise
    except ModelError as error:
        raise ModelStopped("plan", model, "the rewrite of a question that named code", error) from error
    value = answer.get("question")
    return value if isinstance(value, str) else ""


def _leaks_name(question: str, files: list[SourceFile]) -> bool:
    """Reject whole-word file parts and all repository definition names."""
    return bool(_name_pattern(_repo_names(files)).search(question))


def _repo_names(files: list[SourceFile]) -> frozenset[str]:
    """Return every path part, file stem and definition name a question must not use."""
    names = {part for file in files for part in Path(file.path).parts}
    names.update(Path(file.path).stem for file in files)
    names.update(piece for file in files if is_js(file.path) for piece in _name_pieces(file.path))
    names.update(name for file in files for name in file.definitions)
    return frozenset(name for name in names if name)


def _name_pieces(path: str) -> list[str]:
    """Split a JS file name like `user.service.ts` into the words `user` and `service`. One letter is no word."""
    return [piece for piece in Path(path).stem.split(".") if len(piece) > 1]


@functools.lru_cache(maxsize=4)
def _name_pattern(names: frozenset[str]) -> re.Pattern[str]:
    """Compile one whole-word pattern for every name, once per repository, so checks stay fast on big repos."""
    if not names:
        return re.compile(r"(?!)")
    choices = "|".join(re.escape(name) for name in sorted(names, key=lambda name: (-len(name), name)))
    return re.compile(rf"(?<!\w)(?:{choices})(?!\w)", re.IGNORECASE)


def guess_all(
    model: Model, questions: list[dict[str, Any]], files: list[SourceFile], batch_size: int = 1,
) -> list[dict[str, Any]]:
    """Guess every question. An unusable answer leaves its question out, and more than 20% unusable stops the run.

    Questions go *batch_size* to a call, and the model's workers decide how many calls run at once. Answers are
    read in the questions' order and the limit is checked after each call's answers, so the results and the
    stop are the same as one call at a time. Calls not yet started when the run stops are never made.
    """
    size = max(1, batch_size)
    batches = [questions[start:start + size] for start in range(0, len(questions), size)]
    results: list[dict[str, Any]] = []
    with in_order(lambda batch: _guess_some(model, batch, files), batches, workers_of(model)) as answers:
        for answer in answers:
            results.extend(answer.result())
            left_out = unusable(results)
            if too_many_unusable(len(left_out), len(questions)):
                last = left_out[-1]
                raise TooManyUnusable(
                    f"The guess model gave no usable answer for {len(left_out)} of {len(questions)} questions, "
                    f"more than 20%, so the run stopped with no score. The last error was on question "
                    f"{last['id']}. {last['error']}", left_out)
    return results


def _guess_some(model: Model, batch: list[dict[str, Any]], files: list[SourceFile]) -> list[dict[str, Any]]:
    """Guess one call's questions, several in one request or a lone one in the plain request."""
    return guess_batch(model, batch, files) if len(batch) > 1 else [guess_question(model, batch[0], files)]


def guess_batch(model: Model, questions: list[dict[str, Any]], files: list[SourceFile]) -> list[dict[str, Any]]:
    """Rank several independent questions in one request.

    A model that cannot follow the batch shape falls back to the established
    one-question protocol.  This keeps command/recorded providers from making
    a score less reliable while capable local models avoid most request setup.
    """
    ids = [str(question["id"]) for question in questions]
    schema = {"type": "object", "required": ["guesses"], "properties": {"guesses": {
        "type": "array", "minItems": len(questions), "items": {"type": "object", "required": ["id", "files"],
        "properties": {"id": {"type": "string", "minLength": 1}, "files": {"type": "array", "minItems": 1}}}}}}

    def check(answer: dict[str, Any]) -> str | None:
        guesses = answer.get("guesses")
        if not isinstance(guesses, list) or [item.get("id") for item in guesses] != ids:
            return "The guesses must contain each requested id once, in the requested order."
        file_check = guess_check([file.path for file in files])
        for item in guesses:
            problem = file_check(item)
            if problem:
                return problem
        return None

    try:
        answer = ask_json(model, [{"role": "user", "content": guess_batch_prompt(questions, files)}],
                          schema={"type": "object"}, max_tokens=GUESS_MAX_TOKENS * len(questions),
                          expect=schema, check=check)
    except UnusableAnswer:
        return [guess_question(model, question, files) for question in questions]
    except MissingKey:
        raise
    except ModelError as error:
        raise ModelStopped("guess", model, f"questions {ids[0]} to {ids[-1]}", error) from error
    return [{**lines_read(question, ranked_files(item, files), files), "unusable": False}
            for question, item in zip(questions, answer["guesses"])]


def guess_question(model: Model, question: dict[str, Any], files: list[SourceFile]) -> dict[str, Any]:
    """Ask for a ranked opening order using only paths and purposes.

    An answer that fails its check twice marks the question unusable, with the last error. A timeout or provider
    error raises ModelStopped naming the question.
    """
    try:
        answer = ask_json(model, [{"role": "user", "content": guess_prompt(question, files)}],
                          schema={"type": "object"}, max_tokens=GUESS_MAX_TOKENS, expect=GUESS_SCHEMA,
                          check=guess_check([file.path for file in files]))
    except UnusableAnswer as error:
        return {**question, "unusable": True, "error": error.error}
    except MissingKey:
        raise
    except ModelError as error:
        raise ModelStopped("guess", model, f"question {question.get('id', '')}".strip(), error) from error
    return {**lines_read(question, ranked_files(answer, files), files), "unusable": False}


def scored(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the results that count toward a score, leaving out each unusable one."""
    return [result for result in results if not result.get("unusable")]


def unusable(results: list[dict[str, Any]]) -> list[dict[str, str]]:
    """List each unusable question by id with its last check error."""
    return [{"id": result["id"], "error": result["error"]} for result in results if result.get("unusable")]


def ranked_files(answer: dict[str, Any], files: list[SourceFile]) -> list[str]:
    """Return the listed files a guess names, in its order, once each, leaving out anything not listed.

    A guess names files by their number in the prompt's list. A listed path is taken too, for models that copy it.
    """
    listed = answer.get("files", [])
    listed = listed if isinstance(listed, list) else []
    paths = {file.path for file in files}
    named = (_named_path(value, files, paths) for value in listed)
    return list(dict.fromkeys(path for path in named if path))


def _named_path(value: Any, files: list[SourceFile], paths: set[str]) -> str | None:
    """Return the path a guess means by one value, a number from 1 or a listed path, or None."""
    number = number_of(value)
    if number is not None:
        return files[number - 1].path if 1 <= number <= len(files) else None
    path = relative_path(value) if isinstance(value, str) else None
    return path if path in paths else None


def without_purposes(files: list[SourceFile]) -> list[SourceFile]:
    """Return the files with their one-line purposes left out, for a guess on paths alone."""
    return [dataclasses.replace(file, purpose="") for file in files]


def guess_prompt(question: dict[str, Any], files: list[SourceFile]) -> str:
    """Write the guessing prompt. The file list comes first so a local model can reuse it between questions.

    Files are numbered and the answer names numbers, so a small local model writes a few tokens, not whole paths.
    """
    tree = "\n".join(f"{number} {file.path} # {file.purpose}" if file.purpose else f"{number} {file.path}"
                     for number, file in enumerate(files, 1))
    given = "one-line file purposes" if any(file.purpose for file in files) else "the file names"
    return (
        f"You have only this numbered folder tree and {given}. Name at most "
        f"{GUESS_FILE_LIMIT} files by number, in the order you would open them. "
        'Return only JSON like {"files":[3,1]}.\nFILES\n' + tree
        + "\nQUESTION\n" + question["question"]
    )


def guess_batch_prompt(questions: list[dict[str, Any]], files: list[SourceFile]) -> str:
    """Write one file tree and several questions, rather than repeating the tree per question."""
    tree = "\n".join(f"{number} {file.path} # {file.purpose}" if file.purpose else f"{number} {file.path}"
                     for number, file in enumerate(files, 1))
    listed = "\n".join(f"{question['id']}: {question['question']}" for question in questions)
    return (
        "You have this numbered folder tree. For every question, name at most "
        f"{GUESS_FILE_LIMIT} files by number in opening order. Return only JSON like "
        '{"guesses":[{"id":"q1","files":[3,1]}]}. Keep the question ids and order exactly.\nFILES\n'
        # Keep the established QUESTION marker so simple command adapters that
        # classify Seams requests can recognise this as a guessing request.
        + tree + "\nQUESTION\n" + listed
    )


def lines_read(question: dict[str, Any], ranked: list[str], files: list[SourceFile]) -> dict[str, Any]:
    """Add up the lines opened before the answer file. Never reaching it costs every source line."""
    answer_file = question["answer_file"]
    sizes = {file.path: file.lines for file in files}
    if answer_file not in ranked:
        read = sum(sizes.values())
        first = False
        wrong = ranked
    else:
        read = sum(sizes[path] for path in ranked[:ranked.index(answer_file) + 1])
        first = ranked[0] == answer_file
        wrong = ranked[:ranked.index(answer_file)]
    return {**question, **screens_read(question, ranked, files), "lines_read": read, "first_file_right": first, "missed": answer_file not in ranked,
            "wrong_files": [{"path": path, "lines": sizes[path]} for path in wrong]}


def measures(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Return median lines read, the right-first-time share and the miss share of the scored results."""
    kept = scored(results)
    return {
        "median_lines_read": statistics.median(result["lines_read"] for result in kept),
        **_screen_measures(kept),
        "first_file_share": sum(result["first_file_right"] for result in kept) / len(kept),
        "missed_share": sum(result["missed"] for result in kept) / len(kept),
    }


def _screen_measures(kept: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the median screens and the share answered soon, or nothing for guesses saved before screens were counted."""
    if any("screens_quick" not in item for item in kept):
        return {}
    found = [item for item in kept if not item["missed"]]
    return {
        "median_screens_quick": statistics.median(item["screens_quick"] for item in kept),
        "median_screens_careful": statistics.median(item["screens_careful"] for item in kept),
        "found_soon_quick": sum(item["screens_quick"] <= PATIENCE for item in found) / len(kept),
        "found_soon_careful": sum(item["screens_careful"] <= PATIENCE for item in found) / len(kept),
    }


def _report(
    results: list[dict[str, Any]], planning: list[dict[str, Any]] | None, model_name: str, usable_count: int,
) -> dict[str, Any]:
    """Build the stable machine-readable score report. It rests on question_count of asked_question_count.

    The top-level measures are the held-out ones, repeated in held_out_score. planning_score is the same measures
    on the planning questions, or None when none were guessed.
    """
    kept = scored(results)
    left_out = unusable(results)
    return {
        **measures(kept),
        "question_count": len(kept),
        "asked_question_count": len(results),
        "unusable": left_out,
        "unusable_count": len(left_out),
        "usable_question_count": usable_count,
        "questions": kept,
        "held_out_score": set_score(results),
        "planning_score": set_score(planning) if planning else None,
        "model": safe_name(model_name),
    }


def set_score(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Return one question set's measures with the counts they rest on."""
    kept = scored(results)
    return {**measures(kept), "question_count": len(kept), "asked_question_count": len(results)}
