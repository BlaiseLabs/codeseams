"""Write the score, the worst questions, the structure facts and the models behind them to one shareable HTML file."""

from __future__ import annotations

from collections.abc import Mapping
from html import escape
from pathlib import Path
from typing import Any

from codeseams.model_rules.key_guard import scrub
from codeseams.model_rules.model_names import lines as model_lines
from codeseams.scoring.screens import SCREEN_LINES

REPORT_FILE = "seams-report.html"
WORST_COUNT = 10
_STYLE = ("body{font-family:system-ui,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem;color:#222}"
          "h1{font-size:1.6rem}h2{font-size:1.2rem;margin-top:2rem}li{margin:.2rem 0}.model{font-family:monospace}")


def report_path(root: Path, given: str | None) -> Path:
    """Return where the report goes, seams-report.html at the repo root or the path given with --report."""
    if not given:
        return root / REPORT_FILE
    path = Path(given).expanduser()
    return path if path.is_absolute() else root / path


def write_report(
    path: Path, score: Mapping[str, Any] | None, facts: Mapping[str, Any], models: list[Mapping[str, Any]],
) -> Path:
    """Write one self-contained HTML file with no link to anything outside it, and return its path.

    *score* is None for a run with no model, and then the report says so and shows Model none.
    """
    sections = [_score_section(score), _worst_section(score), _facts_section(facts), _models_section(models)]
    page = ("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\"><title>Seams report</title>"
            f"<style>{_STYLE}</style></head><body><h1>Seams report</h1>\n" + "\n".join(sections)
            + "\n</body></html>\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(scrub(page), encoding="utf-8")
    return path


def shown_path(path: Path, root: Path) -> str:
    """Name the report path relative to the repo root when it is inside it."""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def _section(title: str, ident: str, body: list[str]) -> str:
    """Wrap lines of HTML in one titled section."""
    return f"<section id=\"{ident}\"><h2>{escape(title)}</h2>\n" + "\n".join(body) + "\n</section>"


def _list(items: list[str]) -> str:
    """Make a list of already escaped items, or say none."""
    if not items:
        return "<p>None.</p>"
    return "<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>"


def _score_section(score: Mapping[str, Any] | None) -> str:
    """Show the held-out score, or say that no model was set so there is no score."""
    if score is None:
        return _section("Score", "score", [("<p>No model was set or found, so this report has no score. "
                                           "The structure facts below need no model.</p>")])
    asked = score.get("asked_question_count", score["question_count"])
    rows = [_set_row("Held-out score", score.get("held_out_score") or score, "held-out questions kept aside from planning"),
            _planning_row(score.get("planning_score")),
            f"Held-out questions scored {score['question_count']} of {asked}",
            f"Unusable answers left out {len(score.get('unusable', []))}",
            f"Median lines read {score['median_lines_read']}",
            *_screen_rows(score),
            f"First-file hit rate {score['first_file_share']:.1%}",
            f"Missed questions {score['missed_share']:.1%}"]
    return _section("Score", "score", [_list([escape(row) for row in rows])])


def _screen_rows(score: Mapping[str, Any]) -> list[str]:
    if "median_screens_quick" not in score:
        return []
    row = (f"Median screens of {SCREEN_LINES} lines until the answer shows {score['median_screens_quick']:g} for a quick reader, "
           f"{score['median_screens_careful']:g} for a careful one")
    return [row]


def _set_row(label: str, score: Mapping[str, Any], questions: str) -> str:
    """Say one question set's score as its own labelled number."""
    return (f"{label}, median lines read {score['median_lines_read']}, first file right "
            f"{score['first_file_share']:.1%}, on {score['question_count']} {questions}")


def _planning_row(score: Mapping[str, Any] | None) -> str:
    """Say the planning questions' score, next to the held-out one, or that every question was held out."""
    if not score:
        return "Planning score none, because every question was held out"
    return _set_row("Planning score", score, "planning questions")


def _worst_section(score: Mapping[str, Any] | None) -> str:
    """Show the questions with the most lines read, each with the files a newcomer would wrongly open."""
    questions = list(score["questions"]) if score else []
    worst = sorted(questions, key=lambda item: item["lines_read"], reverse=True)[:WORST_COUNT]
    return _section("Worst questions", "worst", [_list([_worst_item(item) for item in worst])])


def _worst_item(item: Mapping[str, Any]) -> str:
    """Say one worst question and the wrong files opened first, in rank order with their line counts."""
    wrong = [f"{escape(str(file['path']))} ({file['lines']} lines)" for file in item.get("wrong_files", [])]
    opened = f" Opens first {', '.join(wrong)}." if wrong else ""
    return (f"{escape(str(item['question']))}<br>A newcomer reads about {item['lines_read']} lines to find this. "
            f"The answer is in {escape(str(item['answer_file']))}.{opened}")


def _facts_section(facts: Mapping[str, Any]) -> str:
    """Show the structure facts that need no model."""
    largest = facts.get("largest_file")
    body = [f"<p>Source has {facts['source_lines']} lines in {facts['source_files']} files.</p>"]
    if largest:
        body.append(f"<p>The largest file is {escape(largest['path'])} with {largest['lines']} lines "
                    f"({largest['share_pct']:.1f}% of all source lines).</p>")
    groups = [("Files over the line limit", [f"{f['path']} ({f['lines']} lines)" for f in facts["files_over_line_limit"]]),
              ("Functions over the complexity budget",
               [f"{f['function']} ({f['complexity']})" for f in facts["functions_over_complexity"]]),
              ("Functions over the line limit", [f"{f['function']} ({f['lines']} lines)"
                                                 for f in facts["functions_over_line_limit"]]),
              ("Files without a one-line purpose", list(facts["files_without_purpose"]))]
    for title, items in groups:
        body.append(f"<h3>{escape(title)} {len(items)}</h3>" + _list([escape(item) for item in items]))
    return _section("Structure facts", "facts", body)


def _models_section(models: list[Mapping[str, Any]]) -> str:
    """Show one Model line per step, or Model none when no model made the report."""
    return _section("Models", "models", [f"<p class=\"model\">{escape(line)}</p>" for line in model_lines(models)])
