"""Run the guessing job on the bundled sample and say whether a model ranks its two layouts the right way."""

from __future__ import annotations

import statistics
import time
from typing import Any

from codeseams.model_commands.model_sample import Sample
from codeseams.model_rules.usage import Counted
from codeseams.models import ModelError, ModelTimeout, UnusableAnswer, ask_json
from codeseams.scoring.answer_rules import GUESS_SCHEMA, guess_check, shown_name, too_many_unusable
from codeseams.scoring.score import GUESS_MAX_TOKENS, SourceFile, guess_prompt, lines_read, ranked_files

THRESHOLD_PCT = 10
LAYOUTS = ("better", "worse")
BIGGER_MODEL = "Try a larger model, for example one with 12B parameters or more."
NEEDS_PURPOSES = "This model needs one-line descriptions. Set purpose_lines = true in [tool.seams]."


class ModelTestError(Exception):
    """The model did not answer, or too few of its answers were usable, so the test has no result."""


def run_test(model: Counted, sample: Sample) -> dict[str, Any]:
    """Ask every sample question on the better layout, then on the worse one, and measure both.

    All guesses on one layout run before the other, so a local model can reuse the file list it has read.
    """
    guesses: dict[str, list[dict[str, Any]]] = {}
    failed = 0
    total = len(sample.questions) * len(LAYOUTS)
    for layout in LAYOUTS:
        files = sample.better if layout == "better" else sample.worse
        guesses[layout] = []
        for question in sample.questions:
            result = _guess(model, {**question, "answer_file": question[f"{layout}_file"]}, files)
            guesses[layout].append(result)
            failed += result["failed"]
            if too_many_unusable(failed, total):
                raise ModelTestError(f"The model gave no usable answer for {failed} of {total} guesses, more "
                                     f"than 20%, so the test has no result. The last error was on question "
                                     f"{result['id']}. {result['error']}")
    return guesses


def _guess(model: Counted, question: dict[str, Any], files: list[SourceFile]) -> dict[str, Any]:
    """Guess one question and time it. An answer still unusable after the retry is a miss, since the test measures
    the model itself. No answer at all, a timeout or a provider error, stops the test.
    """
    started = time.perf_counter()
    try:
        answer = ask_json(model, [{"role": "user", "content": guess_prompt(question, files)}],
                          schema={"type": "object"}, max_tokens=GUESS_MAX_TOKENS, expect=GUESS_SCHEMA,
                          check=guess_check([file.path for file in files]))
    except UnusableAnswer as error:
        result = {**lines_read(question, [], files), "failed": True, "error": error.error}
    except ModelError as error:
        raise ModelTestError(_no_answer(model, question, error)) from error
    else:
        result = {**lines_read(question, ranked_files(answer, files), files), "failed": False}
    return {**result, "seconds": time.perf_counter() - started}


def _no_answer(model: Counted, question: dict[str, Any], error: Exception) -> str:
    """Say in plain words that the model did not answer, naming the model, the question and the kind of error."""
    kind = "a timeout" if isinstance(error, ModelTimeout) else "a provider error"
    detail = str(error).strip().rstrip(".")
    if model.usage.calls <= 1:
        return (f"Could not reach the model {shown_name(model)} on question {question['id']}, {kind}. {detail}. "
                "Start it, or set another in [tool.seams.model.guess]. The test has no result and nothing was stored.")
    verb = "timed out" if isinstance(error, ModelTimeout) else "failed"
    return (f"The model {shown_name(model)} {verb} on question {question['id']}, {kind}. {detail}. The test has "
            "no result and nothing was stored.")


def ranks_right(better_median: float, worse_median: float) -> bool:
    """Say whether median lines read on the better layout is at least 10% lower than on the worse one.

    It is (worse - better) / worse >= 0.10, worked out without rounding. A worse median of 0 is never right.
    """
    return worse_median > 0 and (worse_median - better_median) * 100 >= THRESHOLD_PCT * worse_median


def summary(guesses: dict[str, list[dict[str, Any]]], sample: Sample, purpose_lines: bool) -> dict[str, Any]:
    """Build the machine-readable result from both layouts' guesses."""
    layouts = {name: _layout(results) for name, results in guesses.items()}
    better, worse = layouts["better"]["median_lines_read"], layouts["worse"]["median_lines_read"]
    every = [result for results in guesses.values() for result in results]
    right = ranks_right(better, worse)
    suggestions = [] if right else [BIGGER_MODEL] + ([] if purpose_lines else [NEEDS_PURPOSES])
    return {
        "sample": sample.language, "question_count": len(sample.questions), "guess_count": len(every),
        "right_first_time_pct": _pct(sum(item["first_file_right"] for item in every), len(every)),
        "seconds_per_question": round(statistics.fmean(item["seconds"] for item in every), 2),
        "layouts": layouts,
        "lower_on_better_pct": round((worse - better) * 100 / worse, 1) if worse else None,
        "threshold_pct": THRESHOLD_PCT, "ranking_correct": right, "ranking": "right" if right else "wrong",
        "purpose_lines": purpose_lines, "suggestions": suggestions,
        "unusable": [{"id": item["id"], "layout": name, "error": item["error"]}
                     for name, results in guesses.items() for item in results if item["failed"]],
        "questions": [_pair(one, two) for one, two in zip(guesses["better"], guesses["worse"])],
    }


def _layout(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Measure one layout's guesses."""
    count = len(results)
    return {
        "median_lines_read": statistics.median(item["lines_read"] for item in results),
        "right_first_time_pct": _pct(sum(item["first_file_right"] for item in results), count),
        "missed_pct": _pct(sum(item["missed"] for item in results), count),
        "unusable_count": sum(item["failed"] for item in results),
        "seconds_per_question": round(statistics.fmean(item["seconds"] for item in results), 2),
    }


def _pct(part: int, whole: int) -> float:
    """Return a share as a percentage with one decimal."""
    return round(part * 100 / whole, 1) if whole else 0.0


def _pair(better: dict[str, Any], worse: dict[str, Any]) -> dict[str, Any]:
    """Show one question's result on both layouts."""
    return {"id": better["id"], "question": better["question"],
            "better_file": better["answer_file"], "worse_file": worse["answer_file"],
            "better_lines_read": better["lines_read"], "worse_lines_read": worse["lines_read"],
            "better_first_file_right": better["first_file_right"],
            "worse_first_file_right": worse["first_file_right"]}


def render(result: dict[str, Any]) -> list[str]:
    """Write the result as plain terminal lines."""
    better, worse = result["layouts"]["better"], result["layouts"]["worse"]
    lines = [
        (f"Tested on the bundled {result['sample'].capitalize()} sample. The same {result['question_count']} "
        "questions ran on a better and a worse layout of one small app."),
        f"{'':<20}{'Better layout':<18}Worse layout",
        f"{'Median lines read':<20}{_lines(better['median_lines_read']):<18}{_lines(worse['median_lines_read'])}",
        (f"{'Right first time':<20}{_pct_text(better['right_first_time_pct']):<18}"
        f"{_pct_text(worse['right_first_time_pct'])}"),
        f"Right first time: {_pct_text(result['right_first_time_pct'])} of {result['guess_count']} guesses.",
        f"Seconds per question: {_seconds(result['seconds_per_question'])}",
        _ranking_line(result),
    ]
    unusable = len(result["unusable"])
    if unusable:
        lines.insert(-1, f"{unusable} {'guess' if unusable == 1 else 'guesses'} gave no usable answer and count "
                         "as misses.")
    return lines + result["suggestions"]


def _ranking_line(result: dict[str, Any]) -> str:
    """Say which way the model ranked the layouts and by how much."""
    verdict = "right" if result["ranking_correct"] else "wrong"
    lower = result["lower_on_better_pct"]
    if lower is None or lower == 0:
        change = "the same on both layouts"
    elif lower > 0:
        change = f"{lower:g}% lower on the better layout"
    else:
        change = f"{-lower:g}% higher on the better layout"
    return f"Ranking: {verdict}. Median lines read is {change}, and it must be at least {THRESHOLD_PCT}% lower."


def _lines(value: float) -> str:
    """Write a line count, keeping a half from an even median."""
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.1f}"


def _seconds(value: float) -> str:
    """Write seconds with one decimal, or two under a second so a fast model does not show 0.0."""
    return f"{value:.1f}" if value >= 1 else f"{value:.2f}"


def _pct_text(value: float) -> str:
    return f"{value:g}%"
