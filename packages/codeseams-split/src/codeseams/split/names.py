"""Read which names a piece of Python code uses, and how it uses self."""

from __future__ import annotations

import ast

from codeseams.split.blockers import is_cast_self, me
from codeseams.split.imports import bound_names, marked_import, wrap_import
from codeseams.split.style import Style


def loads(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def module_names_used(fn: ast.AST, annotations_run: bool) -> set[str]:
    """The module-level names a method reads, by Python's own scoping (symtable): locals, parameters and names
    imported inside the method don't count. Decorators and defaults run when the class is built; annotations run
    then too, unless the file has `from __future__ import annotations`."""
    import copy
    import symtable
    node = copy.deepcopy(fn)
    built = [*node.decorator_list, *node.args.defaults, *[d for d in node.args.kw_defaults if d is not None]]
    anns = [a.annotation for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs + [node.args.vararg, node.args.kwarg]
            if a is not None and a.annotation is not None] + ([node.returns] if node.returns else [])
    node.decorator_list, node.returns = [], None
    node.args.defaults = [ast.Constant(None) for _ in node.args.defaults]
    node.args.kw_defaults = [ast.Constant(None) if d is not None else None for d in node.args.kw_defaults]
    for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs + [node.args.vararg, node.args.kwarg]:
        if a is not None:
            a.annotation = None
    for x in ast.walk(node):  # a local variable's annotation never runs
        if isinstance(x, ast.AnnAssign):
            x.annotation = ast.Constant(None)
        # nested functions' annotations run when the nested def runs, unless annotations are deferred
        if not annotations_run and isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef)) and x is not node:
            x.returns = None
            for a in x.args.posonlyargs + x.args.args + x.args.kwonlyargs + [x.args.vararg, x.args.kwarg]:
                if a is not None:
                    a.annotation = None
    top = symtable.symtable(ast.unparse(ast.Module(body=[node], type_ignores=[])), "<m>", "exec")
    out: set[str] = set()
    todo = list(top.get_children())
    while todo:
        t = todo.pop()
        for sym in t.get_symbols():
            if sym.is_referenced() and (sym.is_global() or (sym.is_free() and False)):
                out.add(sym.get_name())
        todo += t.get_children()
    out |= set().union(*(loads(x) for x in built)) if built else set()
    if annotations_run:
        out |= set().union(*(loads(x) for x in anns)) if anns else set()
    return out


def annotation_names(node: ast.AST) -> set[str]:
    """Names that appear in a function's annotations (parameters, return, annotated assignments)."""
    out: set[str] = set()
    for a in ast.walk(node):
        if isinstance(a, ast.arg) and a.annotation is not None:
            out |= loads(a.annotation)
        if isinstance(a, (ast.FunctionDef, ast.AsyncFunctionDef)) and a.returns is not None:
            out |= loads(a.returns)
        if isinstance(a, ast.AnnAssign):
            out |= loads(a.annotation)
    return out


def runtime_loads(node: ast.AST) -> set[str]:
    """Names used when code runs, leaving out annotations (for files with `from __future__ import annotations`)."""
    skip: set[int] = set()
    for a in ast.walk(node):
        if isinstance(a, ast.arg) and a.annotation is not None:
            skip |= {id(x) for x in ast.walk(a.annotation)}
        if isinstance(a, (ast.FunctionDef, ast.AsyncFunctionDef)) and a.returns is not None:
            skip |= {id(x) for x in ast.walk(a.returns)}
        if isinstance(a, ast.AnnAssign):
            skip |= {id(x) for x in ast.walk(a.annotation)}
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and id(n) not in skip}


def method_span(lines: list[str], m: ast.FunctionDef) -> tuple[int, int]:
    """0-based start (decorators and comments right above) and end (exclusive)."""
    start = min([m.lineno] + [d.lineno for d in m.decorator_list]) - 1
    while start > 0 and lines[start - 1].strip().startswith("#"):
        start -= 1
    return start, m.end_lineno


def mark_type_import(line: str, late_names: set[str], style: Style) -> str:
    """Mark a type import which is also made locally at run time."""
    if bound_by(line) & late_names:
        frm, names = line.split(" import ", 1)
        return marked_import(frm, [name.strip() for name in names.split(",")])
    return wrap_import(line, style)


def self_returning(methods: dict, pool: set[str]) -> set[str]:
    """Methods in *pool* whose every return gives back self, directly or through another such method (self.m(...))."""
    out: set[str] = set()
    changed = True
    while changed:
        changed = False
        for n in pool - out:
            rets = [x for x in _own_nodes(methods[n]) if isinstance(x, ast.Return)]
            def ok(v):
                return (isinstance(v, ast.Name) and v.id == "self") or (
                    isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute) and isinstance(v.func.value, ast.Name)
                    and v.func.value.id == "self" and v.func.attr in out)
            if rets and all(x.value is not None and ok(x.value) for x in rets):
                out.add(n)
                changed = True
    return out


def self_escapes(defs: list, cls_name: str) -> list[str]:
    """Places where bare `self` is used as a value other than `return self` from a method typed to return the class
    (or untyped): passed to a call, used in `with`, assigned, compared, put in a container..."""
    out = []
    for d in defs:
        r = d.returns
        returns_ok = r is None or (isinstance(r, ast.Name) and r.id in (cls_name, "Self")) or \
            (isinstance(r, ast.Constant) and r.value == cls_name)
        parents = {}
        for node in ast.walk(d):
            for ch in ast.iter_child_nodes(node):
                parents[ch] = node
        for x in ast.walk(d):
            if not (isinstance(x, ast.Name) and x.id == me(d)) or isinstance(parents.get(x), ast.arguments):
                continue
            par = parents.get(x)
            if isinstance(par, ast.arg):
                continue
            if isinstance(par, ast.Attribute) and par.value is x:
                continue
            if isinstance(par, ast.Subscript) and par.value is x:
                continue
            if isinstance(par, ast.Return) and returns_ok:
                continue
            if isinstance(par, ast.Call) and par.func is x and me(d) == "self" or is_cast_self(par, cls_name):
                continue
            out.append(f"line {x.lineno}: {type(par).__name__.lower()}")
    return out


def bound_by(line: str) -> set[str]:
    """Names an import line binds."""
    return bound_names(ast.parse(line).body[0])


def _own_nodes(fn: ast.AST):
    """Walk a function without going into nested functions, lambdas or classes."""
    todo = list(ast.iter_child_nodes(fn))
    while todo:
        x = todo.pop()
        yield x
        if not isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            todo += list(ast.iter_child_nodes(x))


def span_with_decorators(node: ast.stmt) -> int:
    """Return the index of the first line of a definition, its decorators included."""
    return min([node.lineno, *(item.lineno for item in getattr(node, "decorator_list", []))]) - 1
