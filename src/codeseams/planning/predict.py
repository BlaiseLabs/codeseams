"""Predict a plan's guessing score on the held-out questions, before any file moves."""

from __future__ import annotations

import hashlib
import json
import random
import statistics
from pathlib import Path
from typing import Any

from codeseams.model_rules.model_names import safe_name
from codeseams.models import Model
from codeseams.planning.plan import Definition
from codeseams.planning.plan_check import Module
from codeseams.scoring.score import (
    SourceFile,
    guess_all,
    measures,
    normal_text,
    scored,
    source_files,
    split_questions,
    without_purposes,
    write_questions,
)

RESAMPLES = 1000
RESAMPLE_SEED = 0
FEW_HELD_OUT = 20
NO_PURPOSE = "No one-line purpose is available."


class PredictError(Exception):
    """A plan cannot be turned into a file list, or the question sets overlap."""


def predict(
    root: Path, definitions: list[Definition], modules: list[Module],
    plan_model: Model | None, guess_model: Model, seed: int = 0,
    questions: list[dict[str, Any]] | None = None, memory: dict[str, Any] | None = None,
    purpose_lines: bool = True, include_tests: bool = False,
) -> dict[str, Any]:
    """Run the guessing test on today's files and on the planned files, with the same held-out questions.

    Nothing is written. The planned files exist only as a list of paths, purposes and line counts. Saved
    questions are used when given, so only the guess model is called. Otherwise the plan model writes them.
    Today's guesses are taken from memory when it holds them for the same files, questions and model, and are
    put there otherwise, so a caller can keep them for the next run. With *purpose_lines* off the guesser sees
    paths alone on both layouts. Test files count only with *include_tests*, as in a score.
    """
    files = list(source_files(root, include_tests=include_tests))
    planned_files, home = planned_layout(files, definitions, modules)
    if questions is None:
        if plan_model is None:
            raise PredictError("There are no saved questions and no plan model to write them.")
        questions = write_questions(files, plan_model, seed)
    planning, held_out = split_questions(questions, seed)
    shared = shared_questions(planning, held_out)
    if shared:
        raise PredictError(f"Held-out question {shared[0]} is also a planning question, so the prediction "
                           "would not be honest.")
    if not purpose_lines:
        files, planned_files = without_purposes(files), without_purposes(planned_files)
    # All guesses on one layout run before the other, so a local model can reuse the file list it has read.
    current, reused = current_guesses(guess_model, held_out, files, memory)
    moved = [{**question, "answer_file": planned_home(question, home)} for question in held_out]
    planned = guess_all(guess_model, moved, planned_files)
    return {**_report(current, planned, len(planning), guess_model.name), "current_reused": reused}


def current_guesses(
    model: Model, held_out: list[dict[str, Any]], files: list[SourceFile], memory: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], bool]:
    """Guess the held-out questions on today's files, or reuse the guesses memory holds for the same inputs.

    Today's guesses do not depend on the plan. They change only with the files, their purposes and line counts,
    the questions or the guess model, and all of those are in the key.
    """
    key = guesses_key(model.name, files, held_out)
    if memory is not None and memory.get("key") == key and _fits(memory.get("results"), held_out):
        return memory["results"], True
    results = guess_all(model, held_out, files)
    if memory is not None:
        memory.update(key=key, results=results)
    return results, False


def guesses_key(model_name: str, files: list[SourceFile], held_out: list[dict[str, Any]]) -> str:
    """Return a digest of everything today's guesses depend on."""
    inputs = [model_name, [[file.path, file.lines, file.purpose] for file in files],
              [[question["id"], question["question"], question["answer_file"]] for question in held_out]]
    return hashlib.sha256(json.dumps(inputs).encode()).hexdigest()


def _fits(results: object, held_out: list[dict[str, Any]]) -> bool:
    """Say whether saved guesses answer exactly the held-out questions, in order, with both measures."""
    if not isinstance(results, list) or len(results) != len(held_out):
        return False
    return all(isinstance(result, dict) and result.get("id") == question["id"] and _complete(result)
               for result, question in zip(results, held_out))


def _complete(result: dict[str, Any]) -> bool:
    """Say whether a saved guess has both measures, or is an unusable answer with its error."""
    if result.get("unusable") is True:
        return isinstance(result.get("error"), str)
    return isinstance(result.get("lines_read"), int) and isinstance(result.get("first_file_right"), bool)


def shared_questions(planning: list[dict[str, Any]], held_out: list[dict[str, Any]]) -> list[str]:
    """Return the held-out ids that match a planning question by id or by normalised text."""
    ids = {question["id"] for question in planning}
    texts = {normal_text(question["question"]) for question in planning}
    return [question["id"] for question in held_out
            if question["id"] in ids or normal_text(question["question"]) in texts]


def planned_layout(
    files: list[SourceFile], definitions: list[Definition], modules: list[Module],
) -> tuple[list[SourceFile], dict[str, str]]:
    """Build the file list a plan describes, and the planned path of each definition.

    A file whose definitions the plan places is replaced by the planned modules. Every other file stays as it
    is. A module becomes one file next to the code it takes, named after the module. Its line count is the lines
    of its definitions, plus each source file's imports and blank lines in proportion to what it takes from it,
    so the planned files add up to about as many lines as today's.
    """
    by_id = {item.identifier: item for item in definitions}
    replaced = {item.path for item in definitions}
    scale = _scale(files, definitions)
    result = [file for file in files if file.path not in replaced]
    taken = {file.path for file in result}
    home: dict[str, str] = {}
    for module in modules:
        members = [by_id[member] for member in module.members if member in by_id]
        if not members:
            continue
        path = _module_path(module.name, members)
        if path in taken:
            raise PredictError(f"Module {module.name} would become {path}, which another file or module has.")
        taken.add(path)
        lines = round(sum(item.lines * scale.get(item.path, 1.0) for item in members))
        result.append(SourceFile(path, lines, module.purpose.strip() or NO_PURPOSE, (), ""))
        home.update((item.identifier, path) for item in members)
    return sorted(result, key=lambda file: file.path), home


def _scale(files: list[SourceFile], definitions: list[Definition]) -> dict[str, float]:
    """Map each source file to its lines over the lines of its definitions."""
    sizes = {file.path: file.lines for file in files}
    defined: dict[str, int] = {}
    for item in definitions:
        defined[item.path] = defined.get(item.path, 0) + item.lines
    return {path: max(sizes.get(path, lines) / lines, 1.0) for path, lines in defined.items() if lines}


def _module_path(name: str, members: list[Definition]) -> str:
    """Put a planned module in the deepest folder that holds all of its members."""
    folders = [item.path.split("/")[:-1] for item in members]
    common = folders[0]
    for folder in folders[1:]:
        while folder[:len(common)] != common:
            common = common[:-1]
    return "/".join([*common, name + _suffix(members)])


def _suffix(members: list[Definition]) -> str:
    """Return the file suffix most members have, so a planned TypeScript module is a .ts file."""
    counts: dict[str, int] = {}
    for item in members:
        suffix = Path(item.path).suffix or ".py"
        counts[suffix] = counts.get(suffix, 0) + 1
    return min(counts, key=lambda suffix: (-counts[suffix], suffix))


def planned_home(question: dict[str, Any], home: dict[str, str]) -> str:
    """Return the planned file that holds the code a question was written from.

    The definition's own module wins. A definition the plan does not list, such as a re-export, stays with the
    module that takes most of its file. A file the plan does not touch keeps its path.
    """
    path, name = question["answer_file"], question.get("definition", "")
    exact = f"{path}::{name}"
    if exact in home:
        return home[exact]
    repeated = sorted(key for key in home if key.startswith(exact + "@"))
    if repeated:
        return home[repeated[0]]
    shares: dict[str, int] = {}
    for key, target in home.items():
        if key.startswith(path + "::"):
            shares[target] = shares.get(target, 0) + 1
    if not shares:
        return path
    return min(shares, key=lambda target: (-shares[target], target))


def gap_interval(
    current: list[float], planned: list[float], resamples: int = RESAMPLES, seed: int = RESAMPLE_SEED,
) -> tuple[float, float]:
    """Return the 90% interval of lines saved in the median, today's minus the plan's.

    The held-out questions are drawn again with replacement, keeping each question's two results together. The
    interval runs from the 5th to the 95th percentile of the resampled gaps.
    """
    randomizer = random.Random(seed)
    count = len(current)
    gaps = []
    for _ in range(resamples):
        picks = randomizer.choices(range(count), k=count)
        gaps.append(statistics.median(current[i] for i in picks) - statistics.median(planned[i] for i in picks))
    cuts = statistics.quantiles(gaps, n=20, method="inclusive")
    return cuts[0], cuts[-1]


def _report(
    current: list[dict[str, Any]], planned: list[dict[str, Any]], planning_count: int, model_name: str,
) -> dict[str, Any]:
    """Build the machine-readable prediction with both layouts on the same questions.

    A question whose answer was unusable on either layout is left out of both, so the layouts stay paired.
    """
    left_out = _unusable(current, "current") + _unusable(planned, "planned")
    dropped = {item["id"] for item in left_out}
    current = [item for item in scored(current) if item["id"] not in dropped]
    planned = [item for item in scored(planned) if item["id"] not in dropped]
    today, plan = measures(current), {**measures(planned), "predicted": True}
    low, high = gap_interval([item["lines_read"] for item in current], [item["lines_read"] for item in planned])
    return {
        "held_out_count": len(current) + len(dropped),
        "scored_question_count": len(current),
        "unusable": left_out,
        "planning_count": planning_count,
        "shared_question_count": 0,
        "current": today,
        "planned": plan,
        "gap": {
            "median_lines_saved": today["median_lines_read"] - plan["median_lines_read"],
            "interval": [low, high], "confidence": 0.9, "resamples": RESAMPLES, "seed": RESAMPLE_SEED,
            "clear": not low <= 0 <= high,
        },
        "model": safe_name(model_name),
        "questions": [_pair(one, two) for one, two in zip(current, planned)],
    }


def _unusable(results: list[dict[str, Any]], layout: str) -> list[dict[str, str]]:
    """List each unusable guess on one layout by question id, with the layout and the last check error."""
    return [{"id": item["id"], "layout": layout, "error": item["error"]} for item in results if item.get("unusable")]


def _pair(current: dict[str, Any], planned: dict[str, Any]) -> dict[str, Any]:
    """Show one held-out question's result on both layouts."""
    return {
        "id": current["id"], "question": current["question"],
        "current_file": current["answer_file"], "planned_file": planned["answer_file"],
        "current_lines_read": current["lines_read"], "planned_lines_read": planned["lines_read"],
        "current_first_file_right": current["first_file_right"],
        "planned_first_file_right": planned["first_file_right"],
    }


def render(prediction: dict[str, Any]) -> list[str]:
    """Return the side-by-side lines for the terminal, in plain words."""
    today, plan = prediction["current"], prediction["planned"]
    count, planning = prediction["held_out_count"], prediction["planning_count"]
    lines = [
        (f"Predicted score on {_plural(count, 'held-out question')}. None of them is one of the "
        f"{_plural(planning, 'planning question')}."),
        f"{'':<20}{'Current layout':<18}Planned layout (predicted)",
        f"{'Median lines read':<20}{_lines(today['median_lines_read']):<18}{_lines(plan['median_lines_read'])}",
        f"{'Right first time':<20}{today['first_file_share']:<18.0%}{plan['first_file_share']:.0%}",
        verdict(prediction["gap"]),
        ("The interval shows how much the choice of questions moves the result, not how the model might answer "
        "another time."),
    ]
    left_out = prediction.get("unusable", [])
    if left_out:
        scored_count = prediction["scored_question_count"]
        lines.append(f"The prediction rests on {scored_count:,} of {count:,} held-out questions. "
                     f"{_plural(len(left_out), 'unusable answer')} left {count - scored_count:,} out.")
        lines.extend(f"  Unusable {item['id']} on the {item['layout']} layout. {item['error']}" for item in left_out)
    if count < FEW_HELD_OUT:
        lines.append(f"Only {_plural(count, 'held-out question')}, so treat this prediction as rough.")
    return lines


def verdict(gap: dict[str, Any]) -> str:
    """Say in one or two sentences whether the plan clearly changes median lines read."""
    low, high = (_lines(value) for value in gap["interval"])
    if not gap["clear"]:
        return (f"No clear difference. The 90% interval for lines saved in the median runs from {low} to {high} "
                "lines.")
    saved = gap["median_lines_saved"]
    change = "save" if saved > 0 else "add"
    return (f"The plan is predicted to {change} about {_lines(abs(saved))} lines read in the median. "
            f"The 90% interval for lines saved runs from {low} to {high} lines.")


def _lines(value: float) -> str:
    """Write a line count with thousands separators, keeping a half from an even median."""
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.1f}"


def _plural(number: int, words: str) -> str:
    """Join a number and words, adding s when needed."""
    return f"{number:,} {words}{'' if number == 1 else 's'}"
