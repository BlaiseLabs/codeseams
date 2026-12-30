"""Make the forced edits a person asked for, and list every one."""

from __future__ import annotations

import ast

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


def force_text(text: str, cls_name: str, methods: list[str], levels: set[str], patched, orig_mod: str) -> tuple[str, list[dict]]:
    """Write the forced edits into the listed methods. Returns the new text and every edit made."""
    cls = next(c for c in ast.parse(text).body if isinstance(c, ast.ClassDef) and c.name == cls_name)
    lines, again = text.splitlines(keepends=True), rebound(ast.parse(text))
    edits: dict[tuple, tuple] = {}  # (line, col) -> (end line, end col, why, method, before, after); one edit per place

    def put(x, why, name, before, after):
        edits.setdefault((x.lineno, x.col_offset), (x.end_lineno, x.end_col_offset, why, name, before, after))
    for name, defs in group_methods(cls).items():
        if name not in methods:
            continue
        for d in defs:
            through = "swapped" in levels and swapped_places(d, patched) or "own_file" in levels and tied_to_file(d, again)
            if through and any(isinstance(x, ast.Name) and x.id == orig_mod or isinstance(x, ast.arg) and x.arg == orig_mod
                               for x in ast.walk(d)):
                raise SplitRefused(f"{name} already uses the name {orig_mod}; can't force it")
            if "own_file" in levels and tied_to_file(d, again):
                stmts, uses = file_places(d, again)
                for s in stmts:
                    put(s, "own_file", name, "global " + ", ".join(s.names), "pass")
                for x in uses:
                    put(x, "own_file", name, x.id, f"{orig_mod}.{x.id}")
            if "hands_self" in levels:
                for x in self_places(d, cls_name):
                    put(x, "hands_self", name, x.id, f'cast("{cls_name}", self)' if me(d) == "self" else f'cast("type[{cls_name}]", cls)')
            if "swapped" in levels:
                for x in swapped_places(d, patched):
                    put(x, "swapped", name, x.id, f"{orig_mod}.{x.id}")
            if "private" in levels:
                for x in private_places(d):
                    at = ast.Name(x.attr, x.ctx, lineno=x.end_lineno, end_lineno=x.end_lineno, end_col_offset=x.end_col_offset,
                                  col_offset=x.end_col_offset - len(x.attr.encode()))
                    put(at, "private", name, x.attr, mangled(cls_name, x.attr))
                if is_private(name):
                    ln = lines[d.lineno - 1].encode()
                    c = ln.index(name.encode(), ln.index(b"def ", d.col_offset))
                    at = ast.Name(name, lineno=d.lineno, end_lineno=d.lineno, col_offset=c, end_col_offset=c + len(name.encode()))
                    put(at, "private", name, name, mangled(cls_name, name))
    log = []
    for (ln, col), (_, end, why, name, before, after) in sorted(edits.items(), reverse=True):
        b = lines[ln - 1].encode()
        lines[ln - 1] = (b[:col] + after.encode() + b[end:]).decode()
        log.append({"method": f"{cls_name}.{name}", "line": ln, "why": why, "before": before, "after": after})
    return "".join(lines), log[::-1]


def force_levels(text: str) -> set[str]:
    """what `--force` covers: everything when no reason is named, or only the reasons listed"""
    asked = {x.strip().replace("-", "_") for x in text.split(",") if x.strip()}
    if asked & {"all", "1", "true"}:
        return set(FORCE)
    if asked - set(FORCE):
        raise SplitRefused(f"can't force {', '.join(sorted(asked - set(FORCE)))}. Use --force for everything, or any of {', '.join(sorted(FORCE))}")
    return asked
