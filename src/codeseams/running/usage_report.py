"""Run seams usage and show the tokens Seams has used on this codebase, by time, command and model."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from codeseams.model_rules import spend
from codeseams.exits import ExitCode
from codeseams.model_rules.forecast import duration

NOTHING = "Seams has used no tokens on this codebase yet."
SET_ONE = ("No limit is set. To set one, add tokens_per_run, tokens_per_day, tokens_per_month or tokens_total to "
           "[tool.seams.limits], or give a command --max-tokens N.")


def add_options(parser: argparse.ArgumentParser) -> None:
    """Add the seams usage options."""
    parser.add_argument("--json", action="store_true", dest="as_json", help="Write the result as JSON.")


def run_usage(root: Path, settings: Any, as_json: bool, stdout: TextIO, stderr: TextIO) -> ExitCode:
    """Add up the record and show what is left of the limits. No model is called."""
    ledger, now = spend.Ledger(root), datetime.now().astimezone()
    try:
        calls = ledger.refresh()
    except OSError as error:
        print(f"Seams could not read {spend.LEDGER_FILE.as_posix()}. {error.strerror}.", file=stderr)
        return ExitCode.TOOL_ERROR
    today = now.date().isoformat()
    times = {"today": _sum(calls, lambda item: item["day"] == today),
             "this month": _sum(calls, lambda item: item["day"][:7] == today[:7]), "all time": _sum(calls)}
    limits = [{"limit": key, "tokens": limit, "used": None if key == "tokens_per_run" else ledger.used(key, "", now)}
              for key, limit in spend.Limits.read(settings).values.items()]
    if as_json:
        record = {"today": times["today"], "this_month": times["this month"], "all_time": times["all time"],
                  "by_command": _by(calls, "command"), "by_model": _by(calls, "model"), "limits": limits,
                  "unreadable_lines": ledger.unreadable, "file": spend.LEDGER_FILE.as_posix()}
        print(json.dumps(record, indent=2), file=stdout)
        return ExitCode.CLEAN
    lines = _lines(calls, times) if calls else [NOTHING]
    if ledger.unreadable:
        lines += ["", f"{ledger.unreadable} lines of {spend.LEDGER_FILE.as_posix()} could not be read and are left out."]
    print("\n".join([*lines, "", *_limit_lines(limits)]), file=stdout)
    return ExitCode.CLEAN


def _sum(calls: Sequence[dict[str, Any]], keep: Callable[[dict[str, Any]], bool] = lambda _: True) -> dict[str, Any]:
    """Add up some calls. The cost is None when any call that used tokens went to a model with no price."""
    kept = [item for item in calls if keep(item)]
    costs = [item.get("cost") for item in kept if item["tokens"]]
    return {"runs": len({item.get("run") for item in kept}), "calls": len(kept), "tokens": sum(item["tokens"] for item in kept),
            "input_tokens": sum(int(item["in"]) for item in kept), "output_tokens": sum(int(item["out"]) for item in kept),
            "cost_usd": None if None in costs else round(sum(costs), 6),
            "model_seconds": round(sum(item.get("seconds") or 0 for item in kept), 1),
            "tokens_estimated": any(item.get("estimated") for item in kept)}


def _by(calls: Sequence[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    """Add up the calls for each command or model, the most tokens first."""
    names = dict.fromkeys(str(item.get(key, "unknown")) for item in calls)
    found = {name: _sum(calls, lambda item, name=name: str(item.get(key, "unknown")) == name) for name in names}
    return dict(sorted(found.items(), key=lambda pair: -pair[1]["tokens"]))


def _lines(calls: Sequence[dict[str, Any]], times: dict[str, dict[str, Any]]) -> list[str]:
    commands = {f"seams {name}": item for name, item in _by(calls, "command").items()}
    models = _by(calls, "model")
    wide = max(len(name) for name in [*times, *commands, *models])
    lines = ["Tokens Seams has used on this codebase", "", f"  {'':{wide}}  {'tokens':>11}  {'cost':>10}  {'runs':>5}  waiting"]
    for number, table in enumerate((times, commands, models)):
        lines += [""] if number else []
        lines += [_row(name.capitalize() if table is times else name, item, wide) for name, item in table.items()]
    if times["all time"]["tokens_estimated"]:
        lines += ["", "Some of these are estimates, since a model did not report its tokens."]
    return lines


def _row(name: str, item: dict[str, Any], wide: int) -> str:
    cost = "no price" if item["cost_usd"] is None else f"${item['cost_usd']:,.4f}"
    waited = duration(item["model_seconds"]).removeprefix("about ") if item["calls"] else "-"
    return f"  {name:{wide}}  {item['tokens']:>11,}  {cost:>10}  {item['runs']:>5,}  {waited}"


def _limit_lines(limits: list[dict[str, Any]]) -> list[str]:
    if not limits:
        return [SET_ONE]
    lines = ["Limits"]
    for item in limits:
        if item["used"] is None:
            lines.append(f"  {item['tokens']:,} tokens for one run")
        else:
            left = max(0, item["tokens"] - item["used"])
            lines.append(f"  {left:,} of {item['tokens']:,} tokens left for {spend.WHERE[item['limit']]}")
    return lines
