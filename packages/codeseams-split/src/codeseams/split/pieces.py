"""Group the loose top-level pieces of a big JavaScript or TypeScript file by job and move each group to its own file."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from codeseams.js_files.js_helper import run_helper
from codeseams.js_files.js_paths import alias_settings
from codeseams.split.js_split import Ask, free_name
from codeseams.split.propose import module_name
from codeseams.split.reasons import SplitRefused

MIN_LINES = 60
TARGET = 600


def move_pieces(root: Path, report: dict[str, Any], ask: Ask, beside: list[str]) -> list[dict[str, Any]]:
    """Move what can move. *beside* names the class helpers just made, whose imports follow what moves."""
    movable = [piece for piece in report["pieces"] if not piece["reasons"]]
    if report["piece_lines"] < MIN_LINES:
        return []
    groups = _grouped(ask(_prompt(report["file"], movable)), movable)
    if not groups and not beside:
        raise SplitRefused("The plan model gave no usable grouping")
    files = [report["file"], *beside]
    made = []
    for group in groups:
        target = free_name(root, report["file"], group["module"])
        texts = [{"path": path, "text": (root / path).read_bytes().decode("utf-8")} for path in files]
        base, aliases = alias_settings(root)
        answer = run_helper("move", {
            "files": texts, "config": {"base": base, "aliases": aliases}, "checked": files,
            "move": {"module": group["module"], "purpose": group["doc"], "target": target,
                     "sources": [[report["file"], group["names"]]]}})
        if "problem" in answer:
            raise SplitRefused(str(answer["problem"]))
        for path, text in answer["files"].items():
            (root / path).write_bytes(text.encode("utf-8"))
        files.append(target)
        made.append({"file": target, "doc": group["doc"], "names": group["names"]})
    return made


def _prompt(file: str, pieces: list[dict[str, Any]]) -> str:
    rows = "\n".join(f"- {', '.join(piece['names'])} ({piece['kind']}, {piece['lines']} lines) {piece['doc']}"
                     + (f" | uses {', '.join(piece['uses'][:12])}" if piece["uses"] else "") for piece in pieces)
    total = sum(piece["lines"] for piece in pieces)
    return f"""These pieces of {file} are {total} lines, too much for a newcomer to read in one file. Put them into a few new
files, grouped by the job a newcomer would come looking for. Pieces that use each other a lot belong together. Aim for files
of about {TARGET} lines, never under {MIN_LINES}. Name each file in snake_case for its job. Write one plain sentence saying
what it holds, for a newcomer.

Return only JSON {{"modules":[{{"module":"...","doc":"...","names":["..."]}}]}}

PIECES
{rows}
"""


def _grouped(answer: dict[str, Any], pieces: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give every piece one home, fold tiny groups away, and order the groups so what others use moves first."""
    home = {name: index for index, piece in enumerate(pieces) for name in piece["names"]}
    owner: dict[int, int] = {}
    groups = []
    for item in answer.get("modules", []):
        mine = dict.fromkeys(home[name] for name in item.get("names", []) if name in home and home[name] not in owner)
        if sum(pieces[index]["lines"] for index in mine) < MIN_LINES:
            continue
        owner.update({index: len(groups) for index in mine})
        groups.append({"module": module_name(str(item.get("module", ""))) or "part",
                       "doc": str(item.get("doc", "")).strip()})
    if not groups:
        return []
    _bring_along(owner, pieces, home)
    line = _fold_small(owner, pieces, _settle(owner, pieces, home))
    for number, group in enumerate(groups):
        group["names"] = [name for index, piece in enumerate(pieces) if owner.get(index) == number for name in piece["names"]]
    return [groups[number] for number in line if groups[number]["names"]]


def _bring_along(owner: dict[int, int], pieces: list[dict[str, Any]], home: dict[str, int]) -> None:
    """A piece left out that a moved one uses goes with it, so no new file has to load the big one."""
    todo = list(owner)
    while todo:
        index = todo.pop()
        for name in pieces[index]["uses"]:
            used = home.get(name)
            if used is not None and used not in owner:
                owner[used] = owner[index]
                todo.append(used)


def _settle(owner: dict[int, int], pieces: list[dict[str, Any]], home: dict[str, int]) -> list[int]:
    """Put the groups in a line where each uses only those before it, and return that line.

    The next group is the one that needs the least from the groups still waiting. What it needs from them comes along to
    it, so two groups that use each other are pulled apart instead of becoming one big pile.
    """
    waiting, line = set(owner.values()), []
    while waiting:
        needs = {group: _needed(group, owner, pieces, home, waiting) for group in waiting}
        group = min(waiting, key=lambda item: (sum(pieces[index]["lines"] for index in needs[item]), item))
        owner.update(dict.fromkeys(needs[group], group))
        waiting.discard(group)
        line.append(group)
    return line


def _needed(group: int, owner: dict[int, int], pieces: list[dict[str, Any]], home: dict[str, int], waiting: set[int]) -> set[int]:
    """Return the pieces of the other waiting groups that *group* uses, directly or through another piece."""
    found: set[int] = set()
    todo = [index for index, item in owner.items() if item == group]
    while todo:
        for name in pieces[todo.pop()]["uses"]:
            used = home.get(name)
            if used is not None and used not in found and owner[used] != group and owner[used] in waiting:
                found.add(used)
                todo.append(used)
    return found


def _fold_small(owner: dict[int, int], pieces: list[dict[str, Any]], line: list[int]) -> list[int]:
    """Join a group too small for a file of its own to its neighbour in the line, which can't make a circle."""
    size = {group: sum(pieces[index]["lines"] for index, item in owner.items() if item == group) for group in line}
    kept: list[int] = []
    for place, group in enumerate(line):
        near = kept[-1] if kept else next((item for item in line[place + 1:] if size[item]), None)
        if size[group] >= MIN_LINES or near is None:
            kept.append(group)
            continue
        size[near] += size[group]
        owner.update({index: near for index, item in owner.items() if item == group})
    return kept
