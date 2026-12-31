"""Save today's problems and the models that scored them in .seams/baseline.json, and compare later code with them."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from codeseams.model_rules.key_guard import scrub
from codeseams.model_rules.model_names import STEPS, read_back, unknown

BASELINE_FILE = Path(".seams") / "baseline.json"
VERSION = 1
_SCORE_FIELDS = ("median_lines_read", "first_file_share", "missed_share", "question_count")


class BaselineError(Exception):
    """A baseline file that is missing, unreadable or not a baseline."""


def problems(facts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return each structure fact over its limit as a problem, sorted by rule, file and symbol.

    A problem is matched by rule, file and symbol, never by line number, so code added above it leaves it the same.
    """
    found = [{"rule": "file_over_line_limit", "file": item["path"], "symbol": "", "measure": item["lines"]}
             for item in facts["files_over_line_limit"]]
    for rule, field, measure in (("function_over_complexity", "functions_over_complexity", "complexity"),
                                 ("function_over_line_limit", "functions_over_line_limit", "lines")):
        found += [{"rule": rule, "file": item["path"], "symbol": item["name"], "measure": item[measure]}
                  for item in facts[field]]
    found += [{"rule": "file_without_purpose", "file": path, "symbol": "", "measure": 0}
              for path in facts["files_without_purpose"]]
    return sorted(found, key=_identity)


def _identity(problem: Mapping[str, Any]) -> tuple[str, str, str]:
    """Return what makes two problems the same problem."""
    return str(problem["rule"]), str(problem["file"]), str(problem["symbol"])


def build(found: list[dict[str, Any]], score: Mapping[str, Any] | None, models: list[Mapping[str, Any]]) -> dict:
    """Make the baseline document.

    Models carry provider, name, step and the digest when the provider reported one, never usage, a key, a URL or a
    path.
    """
    kept = [{key: item[key] for key in ("provider", "name", "step", "digest") if item.get(key)} for item in models]
    summary = {field: score[field] for field in _SCORE_FIELDS} if score else None
    return {"version": VERSION, "models": kept, "score": summary, "problems": found}


def write(root: Path, document: Mapping[str, Any]) -> Path:
    """Write the baseline as sorted JSON so it can be committed and diffed. An existing baseline is replaced."""
    path = root / BASELINE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(scrub(json.dumps(document, indent=2, sort_keys=True)) + "\n", encoding="utf-8")
    return path


def exists(root: Path) -> bool:
    """Say whether the repo has a saved baseline."""
    return (root / BASELINE_FILE).is_file()


def read(root: Path) -> dict[str, Any]:
    """Read the saved baseline, or raise BaselineError with the reason in one sentence."""
    path = root / BASELINE_FILE
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise BaselineError(f"There is no baseline at {BASELINE_FILE.as_posix()}. Run seams baseline first.") from error
    except (OSError, ValueError) as error:
        raise BaselineError(f"The baseline at {BASELINE_FILE.as_posix()} cannot be read as JSON.") from error
    if not isinstance(saved, dict) or not isinstance(saved.get("problems"), list):
        raise BaselineError(f"The baseline at {BASELINE_FILE.as_posix()} has no problems list, so it is not a "
                            "Seams baseline.")
    return saved


def recorded_models(saved: Mapping[str, Any]) -> list[dict[str, str]]:
    """Name the models the baseline recorded, never the ones configured now.

    An empty list means no model made it. A baseline with no models field names an unknown model for each step.
    """
    models = saved.get("models")
    if not isinstance(models, list):
        return [unknown(step) for step in STEPS]
    steps = [step for step in STEPS if any(isinstance(item, dict) and item.get("step") == step for item in models)]
    return [{**read_back(saved, step), "saved_in": BASELINE_FILE.as_posix()} for step in steps]


def compare(saved: Mapping[str, Any], found: list[dict[str, Any]]) -> tuple[list[dict], list[dict]]:
    """Return the problems not in the baseline, and the baselined problems that are now fixed."""
    old = {_identity(item) for item in saved["problems"] if isinstance(item, dict) and _complete(item)}
    now = {_identity(item) for item in found}
    new = [item for item in found if _identity(item) not in old]
    resolved = [item for item in saved["problems"]
                if isinstance(item, dict) and _complete(item) and _identity(item) not in now]
    return new, resolved


def _complete(item: Mapping[str, Any]) -> bool:
    """Say whether a saved problem names its rule, file and symbol."""
    return all(key in item for key in ("rule", "file", "symbol"))


def describe(problem: Mapping[str, Any]) -> str:
    """Say one problem in plain words."""
    where = f"{problem['file']}:{problem['symbol']}" if problem["symbol"] else str(problem["file"])
    words = {"file_over_line_limit": f"has {problem.get('measure')} lines, over the file limit",
             "function_over_complexity": f"has complexity {problem.get('measure')}, over the budget",
             "function_over_line_limit": f"has {problem.get('measure')} lines, over the function limit",
             "file_without_purpose": "has no one-line purpose"}
    return f"{where} {words.get(str(problem['rule']), 'breaks the rule ' + str(problem['rule']))}"
