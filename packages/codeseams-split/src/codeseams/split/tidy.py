"""Tidy the original file's imports after a split, keeping every name other code could import from it."""

from __future__ import annotations

import ast
from pathlib import Path

from codeseams.split.imports import bound_names, marked_import, used_names, wrap_import
from codeseams.split.reasons import SplitRefused
from codeseams.split.style import Style


def _spelled(alias: ast.alias) -> str:
    """Write one imported name as it stands in an import, such as `a as b`."""
    return alias.name + (f" as {alias.asname}" if alias.asname else "")


def _source(stmt: ast.ImportFrom) -> str:
    """Write the module a from-import reads, leading dots included."""
    return "." * stmt.level + (stmt.module or "")


def _replace_lines(lines: list[str], stmt: ast.stmt, new: str) -> None:
    """Put *new* where a statement starts and empty its other lines, so the line numbers below stay right."""
    lines[stmt.lineno - 1 : stmt.end_lineno] = [new] + [""] * (stmt.end_lineno - stmt.lineno)


def export_swapped(text: str, names: list[str], report: dict, style: Style | None = None) -> str:
    """Forced helpers read swapped names as core._ , so core.py has to offer them openly or strict type checkers
    complain. `from x import A` becomes `from x import A as A`; `from x import a as b` becomes `from x import a` plus
    `b = a` after the imports. The same objects, under the same names."""
    report["exported_names"] = []
    for name in names:
        tree = ast.parse(text)
        hit = next(((s, a) for s in tree.body if isinstance(s, ast.ImportFrom) for a in s.names if (a.asname or a.name) == name), None)
        if hit is None or hit[1].asname == hit[1].name:
            continue
        text = _offered(text, tree, hit[0], hit[1], Path(report["file"]).stem, style)
        report["exported_names"].append({"name": name, "in": report["file"]})
    return text


def _offered(text: str, tree: ast.Module, stmt: ast.ImportFrom, alias: ast.alias, module: str, style: Style | None) -> str:
    """Rewrite one import so the name it brings in is openly the file's own."""
    lines, frm = text.splitlines(keepends=True), f"from {_source(stmt)}"
    rest = [_spelled(x) for x in stmt.names if x is not alias]
    new = wrap_import(f"{frm} import {', '.join(rest)}", style) + "\n" if rest else ""
    if alias.asname is None:
        new += f"{frm} import {alias.name} as {alias.name}\n"
    else:
        if any(alias.name in bound_names(x) for x in tree.body):
            raise SplitRefused(f"can't export {alias.asname}: {alias.name} is already used in the file")
        new += f"{frm} import {alias.name}\n"
        # below its own import, which can come after other code
        lines.insert(max(_imports_end(tree), stmt.end_lineno), f"\n# named here, not in the import, so split-out helpers can read it as "
                                         f"{module}.{alias.asname}\n{alias.asname} = {alias.name}\n")
    _replace_lines(lines, stmt, new)
    return "".join(lines)


def _imports_end(tree: ast.Module) -> int:
    """Return the last line of the docstring and imports a file opens with."""
    last = 0
    for x in tree.body:
        doc = isinstance(x, ast.Expr) and isinstance(x.value, ast.Constant)
        if not (isinstance(x, (ast.Import, ast.ImportFrom)) or doc):
            break
        last = x.end_lineno
    return last


def tidy_import_block(text: str, style: Style | None = None) -> str:
    """Merge top-level from-imports of the same module: one line for used names, one marked line for kept ones."""
    lines = text.splitlines(keepends=True)
    groups: dict[tuple[str, bool], list[ast.ImportFrom]] = {}
    for st in ast.parse(text).body:
        if isinstance(st, ast.ImportFrom):
            groups.setdefault((_source(st), "noqa: F401" in lines[st.lineno - 1]), []).append(st)
    for (mod, kept), sts in groups.items():
        if len(sts) < 2:
            continue
        names = list(dict.fromkeys(_spelled(a) for st in sts for a in st.names))
        merged = marked_import(f"from {mod}", names) if kept else wrap_import(f"from {mod} import {', '.join(names)}", style)
        _replace_lines(lines, sts[0], merged + "\n")
        for st in sts[1:]:
            _replace_lines(lines, st, "")
    return "".join(lines)


def tidy_imports(old_text: str, new_text: str, report: dict, style: Style | None = None, keep: set[str] | None = None) -> str:
    """Imports the original file used only for the moved methods: drop plain module imports; keep from-imports, marked,
    so `from <file> import name` still works for anyone outside. With *keep*, only those names are kept."""
    tree = ast.parse(new_text)
    unused = used_names(ast.parse(old_text)) - used_names(tree)
    lines = new_text.splitlines(keepends=True)
    for s in tree.body:
        if not isinstance(s, (ast.Import, ast.ImportFrom)):
            continue
        gone = [a for a in s.names if _name_of(a) in unused and a.asname != a.name]
        if keep is not None and isinstance(s, ast.Import):
            gone = _still_read(lines, s, gone, keep)
        if gone:
            _replace_lines(lines, s, _without(s, gone, style, keep))
            report["removed_imports" if isinstance(s, ast.Import) else "kept_imports"] += [_name_of(a) for a in gone]
    return "".join(lines)


def _still_read(lines: list[str], stmt: ast.Import, gone: list[ast.alias], keep: set[str]) -> list[ast.alias]:
    """Mark a plain import the file no longer uses itself but something still reads through it. Return what can go."""
    if any(_name_of(a) in keep for a in gone) and stmt.lineno == stmt.end_lineno:
        _replace_lines(lines, stmt, lines[stmt.lineno - 1].rstrip("\n") + "  # noqa: F401\n")
    return [a for a in gone if _name_of(a) not in keep]


def _name_of(alias: ast.alias) -> str:
    """Return the name an import makes in the file."""
    return alias.asname or alias.name.split(".")[0]


def _without(stmt: ast.Import | ast.ImportFrom, gone: list[ast.alias], style: Style | None, keep: set[str] | None = None) -> str:
    """Write an import again without the names no longer used here. A from-import keeps them on a marked line."""
    if keep is not None and isinstance(stmt, ast.ImportFrom) and any(_name_of(a) in keep for a in gone):
        both = [_spelled(a) for a in stmt.names if a not in gone or _name_of(a) in keep]
        return marked_import(f"from {_source(stmt)}", both, style=style) + "\n"
    stay = ", ".join(_spelled(a) for a in stmt.names if a not in gone)
    if isinstance(stmt, ast.Import):
        return f"import {stay}\n" if stay else ""
    frm = f"from {_source(stmt)}"
    new = wrap_import(f"{frm} import {stay}", style) + "\n" if stay else ""
    return new + (marked_import(frm, [_spelled(a) for a in gone]) + "\n" if keep is None else "")


def write_types(new_text: str, report: dict) -> str:
    """A module-level `NAME = SomeClass()` that a helper imports gets its type written out: `NAME: SomeClass = ...`.
    Type checkers can't always work it out across the new import loop. Nothing changes at run time."""
    tree = ast.parse(new_text)
    classes = {n.name for n in tree.body if isinstance(n, ast.ClassDef)}
    shared = {n for p in report["parts"] for n in p["imports_from_original"]}
    lines = new_text.splitlines(keepends=True)
    for s in tree.body:
        if (isinstance(s, ast.Assign) and len(s.targets) == 1 and isinstance(s.targets[0], ast.Name)
                and s.targets[0].id in shared and isinstance(s.value, ast.Call) and isinstance(s.value.func, ast.Name)
                and s.value.func.id in classes and s.lineno == s.end_lineno):
            n, k = s.targets[0].id, s.value.func.id
            old = lines[s.lineno - 1]
            new = old.replace(f"{n} = ", f"{n}: {k} = ", 1)
            if new != old:
                lines[s.lineno - 1] = new
                report.setdefault("types_written", []).append(f"{n}: {k}")
    return "".join(lines)
