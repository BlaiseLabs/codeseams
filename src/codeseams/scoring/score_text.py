"""Print the structure facts and the score as plain text in the terminal."""

from __future__ import annotations

from codeseams.scoring.screens import PATIENCE, SCREEN_LINES


def print_facts(facts: dict[str, object]) -> None:
    """Print a short terminal report for the model-free facts."""
    largest = facts["largest_file"]
    print(f"Source: {facts['source_lines']} lines in {facts['source_files']} files")
    if largest is None:
        print("Largest file: none")
    else:
        print(f"Largest file: {largest['path']} has {largest['lines']} lines ({largest['share_pct']:.1f}%)")
    _print_items("Files over line limit", facts["files_over_line_limit"], "path", "lines")
    _print_items("Functions over complexity budget", facts["functions_over_complexity"], "function", "complexity")
    _print_items("Functions over line limit", facts["functions_over_line_limit"], "function", "lines")
    _print_items("Files without a one-line purpose", facts["files_without_purpose"])
    _print_items("Vague module names", facts["vague_module_names"])


def print_score(report: dict[str, object]) -> None:
    """Print a short score in newcomer language."""
    if report["usable_question_count"] < 30:
        print(f"Based on {report['question_count']} questions")
    else:
        print(f"Scored {report['question_count']} held-out questions")
    print(f"The score rests on {report['question_count']} of {report['asked_question_count']} questions.")
    print(held_out_line(report))
    print(planning_line(report))
    print(f"Median lines read: {report['median_lines_read']}")
    if "median_screens_quick" in report:
        print(screens_line(report))
    print(f"First-file hit rate: {report['first_file_share']:.1%}")
    print(f"Missed questions: {report['missed_share']:.1%}")
    unusable = report["unusable"]
    print(f"Unusable answers: {len(unusable)}. Each question with one is left out of the score.")
    for item in unusable:
        print(f"  {item['id']}. {item['error']}")
    worst = sorted(report["questions"], key=lambda item: item["lines_read"], reverse=True)[:3]
    if worst:
        print("Worst questions:")
        for item in worst:
            print(f"  Reads about {item['lines_read']} lines to find {item['question']}")


def screens_line(report: dict[str, object]) -> str:
    """Say the reading in screens, the one measure that is fair between one big file and many small ones."""
    return (f"Median screens of {SCREEN_LINES} lines until the answer shows: {report['median_screens_quick']:g} for a quick "
            f"reader who rules out a wrong file at its first screen, {report['median_screens_careful']:g} for one who reads it all\n"
            f"Answered within {PATIENCE} screens: {report['found_soon_quick']:.0%} for the quick reader, "
            f"{report['found_soon_careful']:.0%} for the careful one")


def held_out_line(report: dict[str, object]) -> str:
    """Say the held-out score as its own number, on questions never used to plan."""
    score = report.get("held_out_score") or report
    return (f"Held-out score: median lines read {score['median_lines_read']}, first file right "
            f"{score['first_file_share']:.1%}, on {score['question_count']} held-out questions kept aside from "
            "planning.")


def planning_line(report: dict[str, object]) -> str:
    """Say the score on the planning questions, next to the held-out one, or that there were none to score."""
    score = report.get("planning_score")
    if not score:
        return "Planning score: none, because every question was held out."
    return (f"Planning score: median lines read {score['median_lines_read']}, first file right "
            f"{score['first_file_share']:.1%}, on {score['question_count']} planning questions.")


def _print_items(title: str, values: object, name: str | None = None, measure: str | None = None) -> None:
    """Print one list from the terminal report."""
    values = list(values)
    print(f"{title}: {len(values)}")
    for value in values:
        if name is None:
            print(f"  {value}")
        else:
            print(f"  {value[name]} ({value[measure]})")
