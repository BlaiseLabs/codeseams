"""Rewrite the original file once its helpers exist, without the moved methods and with the helpers as parents."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from codeseams.split.blockers import is_private
from codeseams.split.names import method_span, span_with_decorators
from codeseams.split.original_source import Source
from codeseams.split.reasons import SplitRefused


def rebuilt(source: Source) -> str:
    """Return the original file's new text, its imports not yet tidied."""
    cut = _moved_lines(source)
    hoisted = _hoisted(source, cut)
    imports = "".join(f"from .{Path(part['module']).stem} import {part['name']}  # noqa: E402\n" for part in source.plan["parts"])
    before_class = ("\n\n".join(hoisted) + "\n\n" if hoisted else "") + imports + "\n\n"
    head, aliases = _class_line(source), _aliases(source)
    class_at, alias_at = span_with_decorators(source.cls), _after_docstring(source.cls)
    out = []
    for index, line in enumerate(source.lines):
        if index == class_at:
            out.append(before_class)
        if index == alias_at and aliases:
            out.append(aliases)
        if index not in cut:
            out.append(head if index == source.cls.lineno - 1 else line)
    return re.sub(r"\n{4,}", "\n\n\n", "".join(out))


def _moved_lines(source: Source) -> set[int]:
    """The lines of every moved method, each with one blank line after it so the spacing stays even."""
    cut: set[int] = set()
    for item in (item for name in source.listed for item in source.methods[name]):
        start, end = method_span(source.lines, item)
        if end < len(source.lines) and not source.lines[end].strip():
            end += 1
        cut |= set(range(start, end))
    return cut


def _hoisted(source: Source, cut: set[int]) -> list[str]:
    """Move functions a helper imports above the class, since the helper loads before the rest of the file."""
    texts = []
    for index in sorted(source.hoist):
        start, end = source.with_comments(source.tree.body[index])
        texts.append("".join(source.lines[start:end]).rstrip("\n") + "\n")
        cut |= set(range(start, end))
        source.report["hoisted"].append(source.tree.body[index].name)
    return texts


def _class_line(source: Source) -> str:
    line, name = source.lines[source.cls.lineno - 1], source.name
    parents = ", ".join(part["name"] for part in source.plan["parts"])
    if source.cls.bases or source.cls.keywords:
        new = re.sub(rf"class {name}\(", f"class {name}({parents}, ", line, count=1)
    else:
        new = re.sub(rf"class {name}(\s*):", f"class {name}({parents}):", line, count=1)
    if new == line:
        raise SplitRefused("could not rewrite the class line")
    return new


def _aliases(source: Source) -> str:
    """Name each forced private method in the class again when code that stays still calls it by its short name."""
    gone = set(source.listed)
    left = ast.Module([s for s in source.cls.body if getattr(s, "name", None) not in gone], [])
    still = {x.attr for x in ast.walk(left) if isinstance(x, ast.Attribute) and is_private(x.attr)}
    owner = {name: part["name"] for part in source.plan["parts"] for name in part["methods"]}
    made = [f"{name} = {owner[new]}.{new}" for name, new in source.renamed.items() if name in still]
    source.report["private_aliases"] = made
    if not made:
        return ""
    return "\n    # moved to a helper; named here so the rest of the class still finds them\n" + \
        "".join(f"    {line}\n" for line in made) + "\n"


def _after_docstring(cls: ast.ClassDef) -> int:
    first = cls.body[0]
    if isinstance(first, ast.Expr) and isinstance(getattr(first, "value", None), ast.Constant):
        return first.end_lineno
    return first.lineno - 1 - len(getattr(first, "decorator_list", []))
