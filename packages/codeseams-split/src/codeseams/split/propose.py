"""Propose how to split one big class: a model groups its methods by job, then plain checks fix the plan (2026-12-29).

    python3 proposesplit.py FILE CLASS PKGDIR MODEL_CMD > plan.json

The model sees each method's name, size, first docstring line and which other methods it calls. It returns groups.
The checks then:
  - keep __init__, dunder methods, and anything splitclass would refuse in the class itself
  - give every method exactly one home (unknown names dropped, missing ones stay in the class)
  - fold groups under MIN_LINES into the class
Each kept group becomes one helper class in PKGDIR/<module>.py.
"""
from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable
from pathlib import Path

from codeseams.split.blockers import group_methods, patched_names, reasons, rebound, span
from codeseams.split.reasons import FORCE, SplitRefused

MIN_LINES = 120
TARGET = 700


def facts(path: Path, cls_name: str, force: set[str] = frozenset()) -> tuple[list[dict], ast.ClassDef]:
    tree = ast.parse(path.read_text())
    patched = patched_names(path)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls_name)
    top = {n.name for n in tree.body if hasattr(n, "name")}
    groups = group_methods(cls)
    out = []
    for n, defs in groups.items():
        calls = sorted({x.attr for m in defs for x in ast.walk(m) if isinstance(x, ast.Attribute)
                        and isinstance(x.value, ast.Name) and x.value.id == "self"} & set(groups) - {n})
        stuck = set(reasons(defs, cls, patched, top, path.stem, rebound(tree))) - (force & set(FORCE))
        out.append({"name": n, "lines": sum(span(m) for m in defs), "calls": calls,
                    "doc": (ast.get_docstring(defs[0]) or "").strip().split("\n")[0][:100], "stays": bool(stuck)})
    return out, cls


def snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).lower()


def prompt(cls_name: str, file: str, total: int, ms: list[dict]) -> str:
    rows = "\n".join(f"- {m['name']} ({m['lines']} lines){' [must stay]' if m['stays'] else ''}: {m['doc']}"
                     + (f" | calls {', '.join(m['calls'])}" if m["calls"] else "") for m in ms)
    return f"""Class {cls_name} in {file} is {total} lines, too big for a newcomer to read. Split it into helper
classes, each in its own file, grouped by the job a newcomer would come looking for (for example "inserting rows",
"full-text search"). The class keeps its core: construction, the basic facts about itself, and anything small that
everything else uses. Methods that call each other a lot belong together. Aim for groups of about {TARGET} lines,
never under {MIN_LINES}. Methods marked [must stay] stay in the class.

Name each helper class {cls_name} + a short job word or two in CamelCase (like {cls_name}Search) and its module in
snake_case, starting with the class's own name (like {snake(cls_name)}_search). Write one plain sentence
saying what the group does, for a newcomer.

Return only JSON: {{"parts":[{{"name":"...","module":"...","doc":"...","methods":["..."]}}]}}
Methods not listed in any part stay in the class.

METHODS
{rows}
"""


def module_name(said: str) -> str:
    """Turn the file name a model gave, written with dashes or capitals or not, into snake_case."""
    stem = re.sub(r"\.(py|[cm]?[jt]sx?)$", "", said.split("/")[-1])
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", stem).replace("-", "_").lower()
    return re.sub(r"[^a-z0-9_]", "", words)


def fix(ans: dict, ms: list[dict], pkgdir: str) -> tuple[list[dict], list[str]]:
    size = {m["name"]: m["lines"] for m in ms}
    stays = {m["name"] for m in ms if m["stays"]}
    seen, parts, notes = set(), [], []
    for p in ans.get("parts", []):
        keep = []
        for n in p.get("methods", []):
            if n not in size:
                notes.append(f"model named a method that doesn't exist: {n}")
            elif n in stays:
                notes.append(f"{n} must stay in the class")
            elif n in seen:
                notes.append(f"{n} was in two groups; kept the first")
            else:
                keep.append(n)
                seen.add(n)
        lines = sum(size[n] for n in keep)
        mod = module_name(p.get("module", ""))
        if lines < MIN_LINES:
            notes.append(f"{p.get('name')} is only {lines} lines; its methods stay in the class")
            seen -= set(keep)
            continue
        parts.append({"module": f"{pkgdir}/{mod}.py", "name": p["name"], "doc": p.get("doc", "").strip(),
                      "methods": keep, "lines": lines})
    return parts, notes


def propose(repo: Path, file: str, cls_name: str, force: set[str], ask: Callable[[str], str]) -> dict:
    """Have the plan model group a class's methods by job, then keep only what can really move."""
    found, cls = facts(repo / file, cls_name, force)
    total = cls.end_lineno - cls.lineno + 1
    folder = Path(file).parent.as_posix()
    said = re.search(r"\{.*\}", ask(prompt(cls_name, file, total, found)), re.DOTALL)
    if said is None:
        raise SplitRefused("The plan model gave no usable grouping, so nothing was changed.")
    parts, notes = fix(json.loads(said.group(0)), found, folder)
    left = total - sum(part["lines"] for part in parts)
    kept = [{key: value for key, value in part.items() if key != "lines"} for part in parts]
    return {"file": file, "class": cls_name, "force": sorted(force), "parts": kept, "notes": notes, "class_lines_left": left}
