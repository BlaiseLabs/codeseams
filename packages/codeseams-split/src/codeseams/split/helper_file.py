"""Write one helper file, with the imports its methods need, what a type checker needs to know, and the methods."""

from __future__ import annotations

import ast
import builtins
import textwrap
from dataclasses import dataclass, field

from codeseams.split.blockers import is_cast_self
from codeseams.split.imports import import_line, merge_imports, wrap_import
from codeseams.split.names import annotation_names, bound_by, mark_type_import, method_span, module_names_used
from codeseams.split.original_source import FUNCTIONS, Function, Source
from codeseams.split.reasons import SplitRefused
from codeseams.split.type_block import block, string_annotation_names


@dataclass
class Helper:
    """One helper being written, and the names it needs from elsewhere."""

    source: Source
    part: dict
    moved: list[Function]
    casts: bool
    types: tuple[str, set[str], list[str]]  # the block only type checkers read, its names, and names it couldn't place
    need: set[str] = field(default_factory=set)
    late: set[str] = field(default_factory=set)
    type_only: set[str] = field(default_factory=set)
    from_original: set[str] = field(default_factory=set)

    def used_by(self, method: Function) -> set[str]:
        return module_names_used(method, annotations_run=not self.source.future)


def write_helper(source: Source, part: dict, selfish: set[str]) -> str:
    """Return the helper file's text, and add what it holds to the report."""
    moved = [item for name in part["methods"] for item in source.methods[name]]
    casts = any(is_cast_self(x, source.name) for m in moved for x in ast.walk(m))
    types = block(moved, set(part["methods"]), source.chain(), source.name, selfish, whole=casts)
    helper = Helper(source, part, moved, casts, types)
    _sort_names(helper)
    typed = _type_imports(helper)
    imports = _run_imports(helper, bool(types[0] or typed))
    at_run = set().union(*(bound_by(line) for line in imports)) if imports else set()
    text = _text(helper, merge_imports(imports), merge_imports([line for line in typed if not bound_by(line) <= at_run]))
    source.report["parts"].append({
        "module": part["module"], "name": part["name"], "methods": len(part["methods"]), "lines": text.count("\n"),
        "imports_from_original": sorted(helper.from_original), "type_block_lines": types[0].count("\n"),
        "type_block_missing": sorted(set(types[2]))})
    return text


def _sort_names(helper: Helper) -> None:
    """Sort what the methods use into names needed when they run, names only types need, and names defined too late."""
    source, moved = helper.source, helper.moved
    helper.need = set().union(*(helper.used_by(m) for m in moved)) & set(source.where)
    noted = set().union(*(annotation_names(m) for m in moved))
    strings = string_annotation_names(moved)
    noted_only = (noted - helper.need) | ({source.name} if helper.casts else set())
    helper.type_only = ((helper.types[1] | strings | noted_only) - helper.need - set(dir(builtins)) - {"TYPE_CHECKING", "annotations"})
    helper.late = {name for name in helper.need if _is_late(source, name)}
    helper.need -= helper.late
    for method in moved:
        got = sorted(helper.used_by(method) & helper.late)
        if got:
            source.late_for[id(method)] = got
            source.report["late_imports"].append({"method": method.name, "names": got})
    helper.type_only |= helper.late & (noted | strings | helper.types[1])


def _is_late(source: Source, name: str) -> bool:
    """The class itself, and names defined after it that aren't functions, are imported inside the methods using them."""
    index, kind = source.where[name]
    return kind == "def" and index >= source.tree.body.index(source.cls) and not isinstance(source.tree.body[index], FUNCTIONS)


def _type_imports(helper: Helper) -> list[str]:
    source, lines = helper.source, []
    for name in sorted(helper.type_only):
        if name in source.where:
            index, kind = source.where[name]
            lines.append(import_line(source.tree.body[index], name) if kind == "import" else f"from .{source.module} import {name}")
        elif name in source.typed_where:
            lines.append(import_line(source.typed_where[name], name))
        elif name in ("Any", "Self"):
            lines.append(f"from {'typing' if name == 'Any' else source.style.self_from} import {name}")
        elif name not in helper.part["methods"]:
            helper.types[2].append("type name " + name)
    return lines


def _run_imports(helper: Helper, typed: bool) -> list[str]:
    source, part, imports = helper.source, helper.part, []
    for name in sorted(helper.need):
        index, kind = source.where[name]
        if kind == "import":
            imports.append(import_line(source.tree.body[index], name))
            continue
        helper.from_original.add(name)
        if index > source.tree.body.index(source.cls):
            if not isinstance(source.tree.body[index], FUNCTIONS):
                raise SplitRefused(f"{name} is defined after {source.name} and is not a function; can't move it up")
            source.hoist.add(index)
    imports += [f"from .{source.module} import {name}" for name in helper.from_original]
    if helper.casts and "cast" not in helper.need:
        imports.append("from typing import cast")
    if typed:
        imports.append("from typing import TYPE_CHECKING")
    if any(edit["method"] in part["methods"] for edit in source.report["typing_edits"]):
        imports.append(f"from {source.style.self_from} import Self")
    if source.name in helper.need:
        source.report.setdefault("self_type_note", []).append(
            f"{part['name']}: uses {source.name} at run time, so a type checker sees self as {part['name']} here")
    return imports


def _text(helper: Helper, imports: list[str], typed: list[str]) -> str:
    source, part, style = helper.source, helper.part, helper.source.style
    doc = part.get("doc", "").strip()
    about = textwrap.fill(doc, style.width - 4) + "\n\n" + textwrap.fill(
        f"Part of {source.name} in {source.file_name}, split out by Seams. Each method is unchanged.", style.width - 4)
    out = f'"""{about}"""\n' + ("\nfrom __future__ import annotations\n\n" if source.future else "")
    out += "\n".join(wrap_import(line, style) for line in imports) + "\n"
    if typed:
        late = {name for m in helper.moved for name in source.late_for.get(id(m), [])}
        out += "\nif TYPE_CHECKING:\n" + "".join(
            textwrap.indent(mark_type_import(line, late, style), "    ") + "\n" for line in typed)
    out += f"\n\nclass {part['name']}:\n" + f'    """{textwrap.fill(doc, style.width - 8, subsequent_indent="    ")}"""\n\n'
    out += helper.types[0] + "\n" if helper.types[0] else ""
    out += "\n".join(_method_text(source, m) for m in sorted(helper.moved, key=lambda m: m.lineno))
    if _through_original(source, part):  # last, so this file loads on its own, its class ready before the original asks for it
        out += f"\n\n# last on purpose: {source.file_name} imports the class above\nfrom . import {source.module}  # noqa: E402\n"
    return out


def _through_original(source: Source, part: dict) -> bool:
    """Say whether a forced method here reads names through the original file."""
    names = [edit["method"].split(".")[-1] for edit in source.forced if edit["why"] in ("swapped", "own_file")]
    return any(source.renamed.get(name, name) in part["methods"] for name in names)


def _method_text(source: Source, method: Function) -> str:
    """Return the method word for word, with an import inside it for names that are defined later in the file."""
    start, end = method_span(source.lines, method)
    chunk = source.lines[start:end]
    late = source.late_for.get(id(method))
    if late:
        has_doc = len(method.body) > 1 and isinstance(method.body[0], ast.Expr) and \
            isinstance(getattr(method.body[0], "value", None), ast.Constant) and isinstance(method.body[0].value.value, str)
        first = method.body[1] if has_doc else method.body[0]
        indent, at = " " * first.col_offset, first.lineno - 1 - start
        chunk[at:at] = [f"{indent}# defined later in {source.file_name}, so imported when this runs\n",
                        wrap_import(f"{indent}from .{source.module} import {', '.join(late)}", source.style) + "\n"]
    return "".join(chunk).rstrip("\n") + "\n"
