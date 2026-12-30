"""Tidy the original file's imports after a split, keeping every name other code could import from it."""

from __future__ import annotations

import ast
from pathlib import Path

from codeseams.split.imports import bound_names, marked_import, used_names, wrap_import
from codeseams.split.reasons import SplitRefused
from codeseams.split.style import Style


def export_swapped(text: str, names: list[str], report: dict, style: Style | None = None) -> str:
    """Forced helpers read swapped names as core._ , so core.py has to offer them openly or strict type checkers
    complain. `from x import A` becomes `from x import A as A`; `from x import a as b` becomes `from x import a` plus
    `b = a` after the imports. The same objects, under the same names."""
    report["exported_names"] = []
    for n in names:
        tree = ast.parse(text)
        hit = next(((s, a) for s in tree.body if isinstance(s, ast.ImportFrom) for a in s.names if (a.asname or a.name) == n), None)
        if hit is None or hit[1].asname == hit[1].name:
            continue
        s, a = hit
        lines = text.splitlines(keepends=True)
        frm = "from " + "." * s.level + (s.module or "")
        rest = [x.name + (f" as {x.asname}" if x.asname else "") for x in s.names if x is not a]
        new = wrap_import(f"{frm} import {', '.join(rest)}", style) + "\n" if rest else ""
        if a.asname is None:
            new += f"{frm} import {n} as {n}\n"
        else:
            if any(a.name in bound_names(x) for x in tree.body):
                raise SplitRefused(f"can't export {n}: {a.name} is already used in the file")
            new += f"{frm} import {a.name}\n"
            last = 0
            for x in tree.body:
                doc = isinstance(x, ast.Expr) and isinstance(x.value, ast.Constant)
                if not (isinstance(x, (ast.Import, ast.ImportFrom)) or doc):
                    break
                last = x.end_lineno
            lines.insert(last, f"\n# named here, not in the import, so split-out helpers can read it as {Path(report['file']).stem}.{n}\n{n} = {a.name}\n")
        lines[s.lineno - 1] = new
        for k in range(s.lineno, s.end_lineno):
            lines[k] = ""
        text = "".join(lines)
        report["exported_names"].append({"name": n, "in": report["file"]})
    return text


def tidy_import_block(text: str, style: Style | None = None) -> str:
    """Merge top-level from-imports of the same module: one line for used names, one marked line for kept ones."""
    tree = ast.parse(text)
    lines = text.splitlines(keepends=True)
    groups: dict[tuple[str, bool], list[ast.ImportFrom]] = {}
    for st in tree.body:
        if isinstance(st, ast.ImportFrom):
            kept = "noqa: F401" in lines[st.lineno - 1]
            groups.setdefault(("." * st.level + (st.module or ""), kept), []).append(st)
    for (mod, kept), sts in groups.items():
        if len(sts) < 2:
            continue
        names = []
        for st in sts:
            names += [a.name + (f" as {a.asname}" if a.asname else "") for a in st.names]
        merged = list(dict.fromkeys(names))
        text_ = marked_import(f"from {mod}", merged) if kept else wrap_import(
            f"from {mod} import {', '.join(merged)}", style
        )
        first = sts[0]
        lines[first.lineno - 1] = text_ + "\n"
        for k in range(first.lineno, first.end_lineno):
            lines[k] = ""
        for st in sts[1:]:
            for k in range(st.lineno - 1, st.end_lineno):
                lines[k] = ""
    return "".join(lines)


def tidy_imports(old_text: str, new_text: str, report: dict, style: Style | None = None) -> str:
    """Imports the original file used only for the moved methods: drop plain module imports; keep from-imports, marked,
    so `from <file> import name` still works for anyone outside."""
    old_used, tree = used_names(ast.parse(old_text)), ast.parse(new_text)
    new_used = used_names(tree)
    lines = new_text.splitlines(keepends=True)
    edits = []
    for s in tree.body:
        if not isinstance(s, (ast.Import, ast.ImportFrom)):
            continue
        names = [(a, a.asname or a.name.split(".")[0]) for a in s.names]
        gone = [(a, n) for a, n in names if n in old_used and n not in new_used and a.asname != a.name]
        if not gone:
            continue
        stay = [(a, n) for a, n in names if (a, n) not in gone]
        def render(items):
            return ", ".join(a.name + (f" as {a.asname}" if a.asname else "") for a, _ in items)
        if isinstance(s, ast.Import):
            new = f"import {render(stay)}\n" if stay else ""
            report["removed_imports"] += [n for _, n in gone]
        else:
            frm = "from " + "." * s.level + (s.module or "")
            new = (wrap_import(f"{frm} import {render(stay)}", style) + "\n") if stay else ""
            new += marked_import(frm, [a.name + (f" as {a.asname}" if a.asname else "") for a, _ in gone]) + "\n"
            report["kept_imports"] += [n for _, n in gone]
        edits.append((s.lineno - 1, s.end_lineno, new))
    for a, b, new in sorted(edits, reverse=True):
        lines[a:b] = [new]
    return "".join(lines)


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
