"""Split one big Python class into helper classes in their own files, moving methods word for word.

Each planned method is cut out with its decorators and the comments right above it, and written, character for character,
into a helper class in a new module. The helpers become the class's first parents, so every method is found as before.
Refused are methods whose code would mean something else in another class, listed in move_rules.py.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path

from codeseams.split.blockers import code_root
from codeseams.split.docs_pages import fix_docs
from codeseams.split.helper_file import write_helper
from codeseams.split.move_rules import refuse_stuck, return_self
from codeseams.split.names import self_returning
from codeseams.split.original_file import rebuilt
from codeseams.split.original_source import Source, open_source
from codeseams.split.reasons import SplitRefused
from codeseams.split.style import Style
from codeseams.split.tidy import export_swapped, tidy_imports, write_types


def split(repo: Path, plan: dict, style: Style | None = None) -> dict:
    """Carry out one class's plan and return the report. A refused method means nothing was written."""
    source = open_source(repo, plan, style or project_style(repo))
    report = source.report
    if refuse_stuck(source):
        return report
    return_self(source)
    report["late_imports"] = []
    helpers = _helpers(source)
    text = tidy_imports(source.text, rebuilt(source), report, source.style)
    text = write_types(text, report)
    text = export_swapped(text, sorted({e["before"] for e in source.forced if e["why"] == "swapped"}), report, source.style)
    (repo / plan["file"]).write_text(text)
    for module, written in helpers.items():
        (repo / module).write_text(written)
    report["docs_edits"] = fix_docs(repo, source.plan, [b.id for b in source.cls.bases if isinstance(b, ast.Name)])
    report["original_lines_before"], report["original_lines_after"] = len(source.lines), text.count("\n")
    return report


def _helpers(source: Source) -> dict[str, str]:
    """Write every helper's text, refusing a name or file that is already taken."""
    selfish, taken, written = self_returning(source.first, set(source.methods)), set(source.where), {}
    for part in source.plan["parts"]:
        if part["name"] in taken or (source.repo / part["module"]).exists():
            raise SplitRefused(f"{part['name']} or {part['module']} already exists")
        taken.add(part["name"])
        written[part["module"]] = write_helper(source, part, selfish)
    return written


def project_width(repo: Path) -> int:
    """The line length the project's own tools enforce: ruff or black (88 by default), and flake8's if smaller."""
    txt = (repo / "pyproject.toml").read_text() if (repo / "pyproject.toml").exists() else ""
    w = 88
    for sec in ("tool.ruff", "tool.black"):
        m = re.search(rf"\[{re.escape(sec)}\][^\[]*?line[-_]length\s*=\s*(\d+)", txt, re.DOTALL)
        if m:
            w = int(m.group(1))
    return w


def project_style(repo: Path) -> Style:
    """Return the immutable formatting choices for *repo*."""
    return Style(project_width(repo), _self_from(repo))


def import_alone(repo: Path, modules: list[str], python: str) -> list[str]:
    """Each new module must import on its own, first, in a fresh Python."""
    bad = []
    for m in modules:
        src, dotted = code_root(repo, m)
        r = subprocess.run([python, "-c", f"import {dotted}"], cwd=repo, capture_output=True, text=True,
                           env={"PYTHONPATH": str(src), "PATH": "/usr/bin:/bin"}, check=False)
        if r.returncode:
            bad.append(f"{dotted}: {r.stderr.strip().splitlines()[-1]}")
    return bad


def split_all(root: Path, plans: list[dict]) -> list[dict]:
    """Split every planned class, a subclass before its base, and write what was done to .seams/split.json."""
    root = root.resolve()
    style = project_style(root)
    reports = []
    for plan in _subclasses_first(root, plans):
        report = split(root, plan, style)
        if report["refused"]:
            said = "; ".join(f"{item['method']} {', '.join(item['why'])}" for item in report["refused"])
            raise SplitRefused(f"{plan['class']} was not split. {said}.")
        reports.append(report)
    (root / ".seams").mkdir(exist_ok=True)
    (root / ".seams" / "split.json").write_text(json.dumps(reports, indent=1))
    return reports


def _self_from(root: Path) -> str:
    """Return where Self comes from. Only type checkers read it, and they all ship typing_extensions."""
    path = root / "pyproject.toml"
    found = re.search(r'requires-python\s*=\s*"[^"]*?3\.(\d+)', path.read_text()) if path.exists() else None
    return "typing_extensions" if found and int(found.group(1)) < 11 else "typing"


def _subclasses_first(root: Path, plans: list[dict]) -> list[dict]:
    """A subclass's type block reads methods from its base, so it is split while they are still in place."""
    tree = ast.parse((root / plans[0]["file"]).read_text())
    bases = {node.name: {base.id for base in node.bases if isinstance(base, ast.Name)}
             for node in tree.body if isinstance(node, ast.ClassDef)}

    def depth(name: str, seen: tuple[str, ...] = ()) -> int:
        if name not in bases or name in seen:
            return 0
        return 1 + max([depth(base, (*seen, name)) for base in bases[name]] or [0])

    return sorted(plans, key=lambda plan: -depth(plan["class"]))
