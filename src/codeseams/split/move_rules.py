"""Refuse a method that can't move as it is, and give a method that returns self the return type Self."""

from __future__ import annotations

import ast

from codeseams.split.blockers import rebound, swapped_places, tied_to_file
from codeseams.split.imports import bound_names
from codeseams.split.names import loads, self_escapes, self_returning
from codeseams.split.original_source import FUNCTIONS, Source


def refuse_stuck(source: Source) -> bool:
    """Note every planned method that must not move, with why. True means something was refused."""
    class_names = set().union(*(bound_names(s) for s in source.cls.body if not isinstance(s, FUNCTIONS)))
    reset = rebound(source.tree)
    for name in source.listed:
        why = [*_code_reasons(source, name, reset), *_build_reasons(source, name, class_names)]
        if why:
            source.report["refused"].append({"method": name, "why": why})
    return bool(source.report["refused"])


def _code_reasons(source: Source, name: str, reset: set[str]) -> list[str]:
    """What the method's code does that would mean something else in another class or file."""
    code = ast.Module(body=source.methods[name], type_ignores=[])
    why = []
    if any(isinstance(x, ast.Call) and isinstance(x.func, ast.Name) and x.func.id == "super" and not x.args for x in ast.walk(code)):
        why.append("uses super() with no arguments")
    if _is_mangled(name) or any(isinstance(x, ast.Attribute) and _is_mangled(x.attr) for x in ast.walk(code)):
        why.append("uses a double-underscore private name")
    if "__class__" in loads(code):
        why.append("uses __class__")
    escapes = self_escapes(source.methods[name], source.name)
    if escapes:
        why.append("hands self to other code as the whole class (" + ", ".join(escapes) + "); a type checker can't "
                   "see a helper as the whole class, so it stays")
    if tied_to_file(code, reset):
        why.append("uses global, __name__, __file__ or a value of the file that gets reset, which would mean this helper's file instead")
    swapped = sorted({x.id for x in swapped_places(code, source.patched)})
    if swapped:
        why.append("the tests swap " + ", ".join(swapped) + " on the original module, and a moved method would miss the swap")
    return why


def _is_mangled(name: str) -> bool:
    return name.startswith("__") and not name.endswith("__")


def _build_reasons(source: Source, name: str, class_names: set[str]) -> list[str]:
    """Only decorators and defaults run while the class is built, so only they can see names from the class body."""
    why = []
    for item in source.methods[name]:
        built = [*item.decorator_list, *item.args.defaults, *[k for k in item.args.kw_defaults if k is not None]]
        seen = set().union(*(loads(x) for x in built)) if built else set()
        hit = (seen & class_names) - set(source.where) - {name}
        if hit:
            why.append("its decorators or defaults use a name from the class body: " + ", ".join(sorted(hit)))
    return why


def return_self(source: Source) -> None:
    """Turn "-> Table" into "-> Self" on methods that only ever return self, the one edit made to a free method.

    Inside a helper, a type checker sees self as the helper, not the whole class. Self is the type of whatever self is,
    so callers on a Table still get a Table. Every other mention of the class keeps its name.
    """
    source.report["typing_edits"] = []
    selfish = self_returning(source.first, set(source.listed))
    for name in source.listed:
        method = source.first[name]
        said = method.returns
        names_class = (isinstance(said, ast.Name) and said.id == source.name) or \
                      (isinstance(said, ast.Constant) and said.value == source.name)
        if name not in selfish or not names_class or said.lineno != said.end_lineno:
            continue
        line = source.lines[said.lineno - 1]
        start = len(line.encode()[:said.col_offset].decode())
        end = len(line.encode()[:said.end_col_offset].decode())
        source.lines[said.lineno - 1] = f"{line[:start]}Self{line[end:]}"
        method.returns = ast.Name("Self", ast.Load())
        source.report["typing_edits"].append({"method": name, "line": said.lineno, "before": f"-> {line[start:end]}",
                                              "after": "-> Self"})
