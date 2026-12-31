"""Make the forced edits a person asked for, and list every one."""

from __future__ import annotations

import ast
from collections.abc import Collection, Iterator
from dataclasses import dataclass

from codeseams.split.blockers import (
    file_places,
    group_methods,
    is_private,
    mangled,
    me,
    private_places,
    rebound,
    self_places,
    swapped_places,
    tied_to_file,
)
from codeseams.split.reasons import FORCE, SplitRefused


@dataclass(frozen=True)
class _Job:
    """What one forced split may rewrite."""

    cls_name: str
    levels: set[str]
    patched: Collection[str]
    orig_mod: str
    again: set[str]  # names of the file that some function sets again
    lines: list[str]


_Edit = tuple[ast.AST, str, str, str]  # the place, the reason, the text before and the text after


def force_text(text: str, cls_name: str, methods: list[str], levels: set[str], patched, orig_mod: str) -> tuple[str, list[dict]]:
    """Write the forced edits into the listed methods. Returns the new text and every edit made."""
    tree, lines = ast.parse(text), text.splitlines(keepends=True)
    cls = next(c for c in tree.body if isinstance(c, ast.ClassDef) and c.name == cls_name)
    job = _Job(cls_name, levels, patched, orig_mod, rebound(tree), lines)
    edits: dict[tuple, tuple] = {}  # (line, col) -> (end col, why, method, before, after); one edit per place
    for name, defs in group_methods(cls).items():
        if name not in methods:
            continue
        for x, why, before, after in (edit for d in defs for edit in _method_edits(d, name, job)):
            edits.setdefault((x.lineno, x.col_offset), (x.end_col_offset, why, name, before, after))
    log = []
    for (ln, col), (end, why, name, before, after) in sorted(edits.items(), reverse=True):
        b = lines[ln - 1].encode()
        lines[ln - 1] = (b[:col] + after.encode() + b[end:]).decode()
        log.append({"method": f"{cls_name}.{name}", "line": ln, "why": why, "before": before, "after": after})
    return "".join(lines), log[::-1]


def _method_edits(d: ast.AST, name: str, job: _Job) -> Iterator[_Edit]:
    """every edit one method needs. When two reasons want the same place, the first one here gets it."""
    tied = "own_file" in job.levels and tied_to_file(d, job.again)
    swapped = swapped_places(d, job.patched) if "swapped" in job.levels else []
    if (tied or swapped) and _uses_name(d, job.orig_mod):
        raise SplitRefused(f"{name} already uses the name {job.orig_mod}; can't force it")
    if tied:
        yield from _file_edits(d, job)
    if "hands_self" in job.levels:
        typed = f'cast("{job.cls_name}", self)' if me(d) == "self" else f'cast("type[{job.cls_name}]", cls)'
        yield from ((x, "hands_self", x.id, typed) for x in self_places(d, job.cls_name))
    yield from ((x, "swapped", x.id, f"{job.orig_mod}.{x.id}") for x in swapped)
    if "private" in job.levels:
        yield from _private_edits(d, name, job)


def _uses_name(d: ast.AST, name: str) -> bool:
    """say whether a method already has something of its own called *name*"""
    return any(isinstance(x, ast.Name) and x.id == name or isinstance(x, ast.arg) and x.arg == name for x in ast.walk(d))


def _file_edits(d: ast.AST, job: _Job) -> Iterator[_Edit]:
    """read a name that belongs to the original file through that file, and drop the `global` line"""
    stmts, uses = file_places(d, job.again)
    yield from ((s, "own_file", "global " + ", ".join(s.names), "pass") for s in stmts)
    yield from ((x, "own_file", x.id, f"{job.orig_mod}.{x.id}") for x in uses)


def _private_edits(d: ast.AST, name: str, job: _Job) -> Iterator[_Edit]:
    """write private names the way Python stores them, where they are used and where the method is defined"""
    for x in private_places(d):
        start = x.end_col_offset - len(x.attr.encode())
        yield _name_at(x.attr, x.end_lineno, start), "private", x.attr, mangled(job.cls_name, x.attr)
    if is_private(name):
        line = job.lines[d.lineno - 1].encode()
        start = line.index(name.encode(), line.index(b"def ", d.col_offset))
        yield _name_at(name, d.lineno, start), "private", name, mangled(job.cls_name, name)


def _name_at(name: str, line: int, start: int) -> ast.Name:
    """a stand-in for a name the syntax tree gives no place of its own"""
    return ast.Name(name, lineno=line, end_lineno=line, col_offset=start, end_col_offset=start + len(name.encode()))


def force_levels(text: str) -> set[str]:
    """what `--force` covers: everything when no reason is named, or only the reasons listed"""
    asked = {x.strip().replace("-", "_") for x in text.split(",") if x.strip()}
    if asked & {"all", "1", "true"}:
        return set(FORCE)
    if asked - set(FORCE):
        raise SplitRefused(f"can't force {', '.join(sorted(asked - set(FORCE)))}. Use --force for everything, or any of {', '.join(sorted(FORCE))}")
    return asked
