"""Recommend splitting a file, leaving it, or asking its owner, from how small it could get."""

from __future__ import annotations

SPLIT_AT = 0.5  # recommend a split when the file would shrink by at least half
LONG_FILE = 1000  # lines. Past this a file of loose functions is worth pointing somewhere else
LITTLE = 0.33  # under a third smaller, the measured case read worse, not better


def _nothing(r: dict) -> str:
    """Say why there is nothing to split, naming one very long function when that is the reason."""
    long = max(r.get("long_functions", []), key=lambda item: item["lines"], default=None)
    if long:
        return (f"Leave it. {long['name']} is one very long function. Its parts share its values, so breaking "
                "it up would be a rewrite and not a move. The map below lets you jump to a part.")
    if r["lines"] > LONG_FILE and r.get("language") != "js":
        return ("No class here is big enough to need splitting. What's left is loose functions and values, and seams split "
                "doesn't move those in Python. seams plan suggests smaller modules for the whole project, this file included.")
    return "No class here is big enough to need splitting."


def verdict(r: dict) -> tuple[str, str]:
    n = r["lines"]
    cut, fcut = 1 - r["after_free"] / n, 1 - r["after_force"] / n
    if not r["classes"] and not r.get("piece_lines"):
        return "nothing_to_do", _nothing(r)
    if r["stands_alone"]:
        return "ships_alone", ("Leave it. This file is used on its own, so splitting it would break how it's installed. "
                               "The project would first need a build step that joins the pieces back into one file.")
    if not r["tests_found"]:
        return "no_proof", ("There are no tests, so nothing could prove a split changed nothing. "
                            "I'd write tests for the big class first.")
    if r.get("tests_reach_pct", 100) < 30:
        return "no_proof", (f"The tests run only {r['tests_reach_pct']}% of this file, so passing them proves little. "
                            "I'd add tests first.")
    if cut >= SPLIT_AT:
        return "split", f"Split it. About {cut:.0%} of the file can move with no forced edits."
    if fcut >= SPLIT_AT:
        return "your_call", (f"I'd leave it unless you want to force it. For free it only gets {cut:.0%} smaller. "
                             f"Forced, it could get {fcut:.0%} smaller.")
    if cut >= LITTLE:
        return "your_call", f"It can get {cut:.0%} smaller, which may or may not help a reader. Your call."
    return "leave", (f"Leave it. For free it only gets {cut:.0%} smaller, and force only takes that to {fcut:.0%}. "
                     "More files without a much smaller big one can be harder to read.")
