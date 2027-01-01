"""Print why a big file can or cannot be split, how small it could get and what force would edit."""

from __future__ import annotations

from typing import Any

from codeseams.split import js_reasons, loose, reasons
from codeseams.split.long_functions import show_long


def show(report: dict[str, Any]) -> str:
    """Return the whole report as plain text, the recommendation first."""
    lines = [f"{report['file']} has {report['lines']:,} lines.", "", "RECOMMENDATION", f"  {report['say']}"]
    if report["classes"] or report.get("piece_lines") or report.get("loose"):
        lines += ["", *_sizes(report), "", *_held(report), "", *_proof(report)]
    if report["stands_alone"]:
        lines += ["", "USED ON ITS OWN", *(f"  {why}" for why in report["stands_alone"])]
    return "\n".join([*lines, *show_long(report.get("long_functions", []))])


def _sizes(report: dict[str, Any]) -> list[str]:
    edits = sum(report["force_edits"].values())
    lines = ["HOW SMALL THE FILE CAN GET", f"  now         {report['lines']:>6,} lines",
             f"  split       {report['after_free']:>6,}"]
    if report["after_force"] < report["after_free"]:
        lines.append(f"  with force  {report['after_force']:>6,}, after {edits} listed edit{'s' if edits != 1 else ''}")
    return lines


def _held(report: dict[str, Any]) -> list[str]:
    """Say what holds the rest, the biggest reason first, and whether force gets past it."""
    table = js_reasons if report.get("language") == "js" else loose if report.get("loose") else reasons
    lines = ["WHAT HOLDS THE REST"] if report["held"] else []
    for key, held in sorted(report["held"].items(), key=lambda item: -item[1]["lines"]):
        name, why = table.WHY[key]
        count = held["methods"]
        lines += [f"  {held['lines']:>6,} lines in {count} place{'s' if count != 1 else ''}. {name[0].upper()}{name[1:]}.",
                  f"         {why}", f"         For example {', '.join(held['examples'])}."]
        if key == "swapped":
            lines.append(f"         {_swaps(report['swapped_names'])}")
        lines.append(f"         {_way_out(key, table.FORCE)}")
    return lines


def _swaps(names: dict[str, list[str]]) -> str:
    shown = ", ".join(f"{name} in {places[0].partition(':')[0]}" for name, places in list(names.items())[:3])
    more = len(names) - 3
    return f"The tests swap {shown}{f' and {more} more' if more > 0 else ''}."


def _way_out(key: str, force: dict[str, str]) -> str:
    if force is loose.FORCE:
        return "It stays."
    if key in force:
        return f"--force would {force[key]}."
    return "It stays." if key in ("special", "default_export", "loose") else "Force can't do this one. A person would have to rework it."


def _proof(report: dict[str, Any]) -> list[str]:
    count = report["tests_found"]
    reach = f", which run {report['tests_reach_pct']}% of this file" if "tests_reach_pct" in report else ""
    return ["PROOF", f"  {count:,} test file{'s' if count != 1 else ''}{reach}. Tests are never edited, forced or not."]
