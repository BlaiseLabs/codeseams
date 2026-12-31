"""Run seams models test, store or clear the unreliable mark, and print the result."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO

from codeseams.model_rules import forecast, model_names
from codeseams.running.asks import guess_asks
from codeseams.exits import ExitCode
from codeseams.model_rules.key_guard import mask_config
from codeseams.model_commands.local_model import find_local_model
from codeseams.model_rules.model_groups import group_configs
from codeseams.model_rules.model_marks import MARKS_FILE, is_unreliable, model_label, record
from codeseams.model_commands.model_sample import load_sample
from codeseams.model_commands.model_test import ModelTestError, render, run_test, summary
from codeseams.models import ModelError
from codeseams.models import load as load_model
from codeseams.models.registry import providers
from codeseams.model_rules.prices import price_for
from codeseams.running.run_log import LOG
from codeseams.model_rules.settings import SettingsError
from codeseams.model_rules.usage import Counted, Usage

NO_MODEL = ("No model was found, so there is nothing to test. Set one in [tool.seams.model] or start Ollama "
            "(localhost:11434) or LM Studio (localhost:1234) with a model.")
PYTHON_MARKERS = ("pyproject.toml", "setup.py", "setup.cfg")


def run_models_test(
    root: Path, settings: Any, sample: str, as_json: bool, stdout: TextIO, stderr: TextIO,
) -> ExitCode:
    """Test the guess model on the bundled sample. Either ranking exits 0. No result exits 2 and stores nothing."""
    purpose_lines = bool(settings.get("purpose_lines", True))
    try:
        config = _guess_config(settings, stderr)
    except SettingsError as error:
        print(f"Settings error: {error}", file=stderr)
        return ExitCode.TOOL_ERROR
    if config is None:
        print(NO_MODEL, file=stderr)
        return ExitCode.TOOL_ERROR
    usage = Usage()
    try:
        LOG.debug("The guess model table is %s", mask_config(config))
        model = Counted(load_model(dict(config)), usage, price_for(config, settings.get("prices")))
        model.label = model_names.label(config)
        bundled = load_sample(_language(root, sample), purpose_lines)
        count = len(bundled.questions)
        forecast.before([*guess_asks(bundled.better, count), *guess_asks(bundled.worse, count)], forecast.OneModel(model))
        result = summary(run_test(model, bundled), bundled, purpose_lines)
    except (ModelError, ModelTestError, ValueError, TypeError, OSError) as error:
        calls = f" {usage.line()}" if usage.calls else ""
        print(f"Model test error: {error}{calls}", file=stderr)
        return ExitCode.TOOL_ERROR
    result.update(usage=usage.as_json(), models=[model_names.entry("guess", config, model.name)])
    try:
        had = record(root, config, purpose_lines, None if result["ranking_correct"] else _entry(result))
    except OSError as error:
        print(f"Model test error: could not write {MARKS_FILE.as_posix()}. {error}", file=stderr)
        return ExitCode.TOOL_ERROR
    result.update(marked_unreliable=not result["ranking_correct"], mark_cleared=result["ranking_correct"] and had,
                  mark_file=MARKS_FILE.as_posix())
    _show(result, as_json, stdout)
    return ExitCode.CLEAN


def run_models_list(settings: object, as_json: bool, stdout: TextIO, stderr: TextIO) -> ExitCode:
    """Print usable and failed entry points along with project and user presets."""
    rows = [
        {"name": item.name, "kind": "provider", "source": item.source, "error": item.error}
        for item in providers()
    ]
    presets = settings.get("providers", {})
    rows += [{"name": name, "kind": "preset", "source": "settings", "error": None}
             for name in sorted(presets)]
    duplicates = _duplicates(rows)
    if duplicates:
        name = duplicates[0]
        sources = "; ".join(str(row["source"]) for row in rows if row["kind"] == "provider" and row["name"] == name)
        print(f"Two model providers are named {name!r}: {sources}.", file=stderr)
        return ExitCode.TOOL_ERROR
    if as_json:
        print(json.dumps(rows), file=stdout)
    else:
        for row in rows:
            detail = f" unavailable: {row['error']}" if row["error"] else ""
            print(f"{row['kind']} {row['name']}{detail}", file=stdout)
    return ExitCode.CLEAN


def _duplicates(rows: list[dict[str, object]]) -> list[str]:
    """Return repeated provider names, while presets remain model aliases."""
    names = [str(row["name"]) for row in rows if row["kind"] == "provider"]
    return sorted({name for name in names if names.count(name) > 1})


def _guess_config(settings: Any, stderr: TextIO) -> Mapping[str, Any] | None:
    """Return the guess model table, or a local server's model when no model is set, or None when there is none.

    Only the loopback address is asked when no model is set, so no request ever leaves the machine to look.
    """
    configs = group_configs(settings, lambda: find_local_model(), lambda message: print(message, file=stderr))
    return None if configs is None else configs["guess"]


def _language(root: Path, sample: str) -> str:
    """Pick the sample. Auto means TypeScript for a folder with package.json and no Python project file."""
    if sample != "auto":
        return sample
    javascript = (root / "package.json").is_file() and not any((root / name).is_file() for name in PYTHON_MARKERS)
    return "typescript" if javascript else "python"


def _entry(result: dict[str, Any]) -> dict[str, Any]:
    """Keep what the wrong ranking was, next to the mark."""
    return {"sample": result["sample"], "better_median_lines_read": result["layouts"]["better"]["median_lines_read"],
            "worse_median_lines_read": result["layouts"]["worse"]["median_lines_read"]}


def _show(result: dict[str, Any], as_json: bool, stdout: TextIO) -> None:
    """Print the result as JSON alone on stdout, or as plain lines."""
    if as_json:
        print(json.dumps(result, indent=2), file=stdout)
        return
    lines = render(result)
    if result["marked_unreliable"]:
        lines.append(f"seams plan with this model config now warns that its predicted scores are unreliable, until "
                     f"a test passes. The mark is in {result['mark_file']}.")
    elif result["mark_cleared"]:
        lines.append("The unreliable mark for this model config is cleared, so seams plan trusts its predictions "
                     "again.")
    lines += [Usage.from_json(result["usage"]).line()] + model_names.lines(result["models"])
    print("\n".join(lines), file=stdout)


def plan_warning(root: Path, config: Mapping[str, Any], purpose_lines: bool) -> str | None:
    """Return the warning seams plan prints when the guess model config is marked unreliable, else None."""
    if not config or not is_unreliable(root, config, purpose_lines):
        return None
    return (f"Warning. seams models test found that {model_label(config)} with these settings ranks layouts the "
            "wrong way, so the predicted score is unreliable. Try a larger model, then run seams models test again.")
