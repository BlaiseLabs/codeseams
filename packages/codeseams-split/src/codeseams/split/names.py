"""Read which names a piece of Python code uses, and how it uses self."""

from __future__ import annotations

import ast
import copy
import symtable

from codeseams.split.blockers import parents_of, self_places
from codeseams.split.imports import bound_names, marked_import, wrap_import
from codeseams.split.style import Style


def loads(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def module_names_used(fn: ast.AST, annotations_run: bool) -> set[str]:
    """The module-level names a method reads, by Python's own scoping (symtable): locals, parameters and names
    imported inside the method don't count. Decorators and defaults run when the class is built; annotations run
    then too, unless the file has `from __future__ import annotations`."""
    node = copy.deepcopy(fn)
    run_early = [*node.decorator_list, *node.args.defaults, *[d for d in node.args.kw_defaults if d is not None]]
    if annotations_run:
        run_early += [a.annotation for a in _all_args(node) if a.annotation is not None] + ([node.returns] if node.returns else [])
    node.decorator_list = []
    node.args.defaults = [ast.Constant(None) for _ in node.args.defaults]
    node.args.kw_defaults = [ast.Constant(None) if d is not None else None for d in node.args.kw_defaults]
    _drop_annotations(node)
    for x in ast.walk(node):
        if isinstance(x, ast.AnnAssign):  # a local variable's annotation never runs
            x.annotation = ast.Constant(None)
        # nested functions' annotations run when the nested def runs, unless annotations are deferred
        if not annotations_run and isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _drop_annotations(x)
    return _globals_read(node).union(*map(loads, run_early))


def _all_args(fn: ast.AST) -> list[ast.arg]:
    """Every parameter of a function, *args and **kwargs included."""
    args = fn.args
    return [a for a in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg] if a is not None]


def _drop_annotations(fn: ast.AST) -> None:
    """Take the types off a function's parameters and return value."""
    fn.returns = None
    for a in _all_args(fn):
        a.annotation = None


def _globals_read(fn: ast.AST) -> set[str]:
    """The names a function, or anything nested in it, reads from the module or from Python itself."""
    top = symtable.symtable(ast.unparse(ast.Module(body=[fn], type_ignores=[])), "<m>", "exec")
    out: set[str] = set()
    todo = list(top.get_children())
    while todo:
        table = todo.pop()
        out |= {sym.get_name() for sym in table.get_symbols() if sym.is_referenced() and sym.is_global()}
        todo += table.get_children()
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
        parents = parents_of(d)
        around = [(x, parents.get(x)) for x in self_places(d, cls_name)]
        out += [f"line {x.lineno}: {type(p).__name__.lower()}" for x, p in around if not isinstance(p, (ast.arguments, ast.arg))]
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
