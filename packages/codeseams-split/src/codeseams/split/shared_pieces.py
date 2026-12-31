"""Lower definitions shared by split helpers into modules below the original."""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from codeseams.split.shared_choose import ask_and_group, find_movable, make_state
from codeseams.split.shared_group import break_group_loops
from codeseams.split.shared_write import rewrite_helpers, rewrite_original, write_modules


def lower_shared(repo: Path, reports: list[dict], ask: Callable[[str], str]) -> dict:
    """Move helper dependencies below the original file using the supplied planning model."""
    state = make_state(repo, reports, ask)
    find_movable(state)
    if not state.move:
        return write_empty_result(state)
    ask_and_group(state)
    break_group_loops(state)
    write_modules(state)
    original = rewrite_original(state)
    rewrite_helpers(state)
    return write_result(state, original)


def write_empty_result(state) -> dict:
    """Record a lowering run where no helper dependency could safely move."""
    result = {
        "loop_left_because_of": sorted(state.want), "moved": 0, "modules": [], "stuck": state.stuck,
        "notes": [], "order": [], "original_lines_after": len(state.lines), "reexported": [],
    }
    (state.repo / ".seams" / "lower.json").write_text(json.dumps(result, indent=1))
    return result


def write_result(state, original: str) -> dict:
    """Record and return the result of a completed shared-definition lowering."""
    result = {
        "loop_left_because_of": sorted(state.want - state.move), "moved": len(state.move),
        "modules": [{key: module[key] for key in ("module", "doc", "names", "lines")} for module in state.mods],
        "stuck": state.stuck, "notes": state.notes, "order": state.order,
        "original_lines_after": original.count("\n"), "reexported": sorted(state.move),
    }
    (state.repo / ".seams" / "lower.json").write_text(json.dumps(result, indent=1))
    return result
