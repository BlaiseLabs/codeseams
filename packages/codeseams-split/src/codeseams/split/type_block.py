"""The type-checker-only block for a helper class split out of a bigger class (2026-12-29).

A helper class holds some of a class's methods. At run time `self` is the whole class, so those methods work. A type
checker reads the helper on its own and doesn't know what `self.db` or `self.pks` are. This writes, inside
`if TYPE_CHECKING:`, exactly what the helper's methods use from the rest of the class:
  - other methods and properties: their signatures copied from the class, with `...` for a body
  - attributes: their declared type, or the type of the parameter or constant they are set from, else Any
Nothing in it runs. The moved methods themselves are never touched.
"""
from __future__ import annotations

import ast
import contextlib
from collections.abc import Callable

from codeseams.split.blockers import mangled, me

KEEP_DECOS = {"property", "classmethod", "staticmethod", "overload", "typing.overload", "abstractmethod"}

_INDENT = "        "


def _is(name: str):
    return lambda x: isinstance(x, ast.Name) and x.id == name


def self_attrs(fns: list[ast.AST]) -> set[str]:
    """self.x names, plus the special methods that self[k], len(self), `for _ in self`, `in self` and `with self` use."""
    out: set[str] = set()
    for f in fns:
        is_self = _is(me(f))
        for x in ast.walk(f):
            out |= {x.attr} if isinstance(x, ast.Attribute) and is_self(x.value) else _special_methods(x, is_self)
    return out


def _special_methods(x: ast.AST, is_self: Callable[[ast.AST], bool]) -> set[str]:
    """The special methods Python calls on self for one piece of code."""
    if isinstance(x, ast.Subscript) and is_self(x.value):
        return {{ast.Load: "__getitem__", ast.Store: "__setitem__", ast.Del: "__delitem__"}[type(x.ctx)]}
    if isinstance(x, (ast.For, ast.comprehension)) and is_self(x.iter):
        return {"__iter__"}
    if isinstance(x, ast.Call) and _is("len")(x.func) and x.args and is_self(x.args[0]):
        return {"__len__"}
    if isinstance(x, ast.Compare) and any(isinstance(o, (ast.In, ast.NotIn)) for o in x.ops) and any(map(is_self, x.comparators)):
        return {"__contains__"}
    if isinstance(x, ast.withitem) and is_self(x.context_expr):
        return {"__enter__", "__exit__"}
    return set()


def _deco_ok() -> bool:
    """Keep decorators because a stub must retain their type effect."""
    return True  # keep every decorator: it can change the type, and nothing in this block runs


def _arg(a: ast.arg, default: ast.expr | None) -> str:
    s = a.arg + (f": {ast.unparse(a.annotation)}" if a.annotation else "")
    if default is not None:
        s += (" = " if a.annotation else "=") + ast.unparse(default)
    return s


def signature(f: ast.FunctionDef, indent: str, width: int = 86, selfish: bool = False,
              returns: str | None = None, called: str = "") -> str:
    a = f.args
    pos = a.posonlyargs + a.args
    defs = [None] * (len(pos) - len(a.defaults)) + list(a.defaults)
    parts = [_arg(x, d) for x, d in zip(pos, defs)]
    if a.posonlyargs:
        parts.insert(len(a.posonlyargs), "/")
    if a.vararg:
        parts.append("*" + _arg(a.vararg, None))
    elif a.kwonlyargs:
        parts.append("*")
    parts += [_arg(x, d) for x, d in zip(a.kwonlyargs, a.kw_defaults)]
    if a.kwarg:
        parts.append("**" + _arg(a.kwarg, None))
    # no written return type: a type checker would infer it from the body, but a stub's body is "...", so say it
    ret = f" -> {ast.unparse(f.returns)}" if f.returns else (" -> Self" if selfish else " -> Any")
    if returns:
        ret = f" -> {returns}"
    if f.name == "__init__" and not f.returns:
        ret = " -> None"
    kw = "async def" if isinstance(f, ast.AsyncFunctionDef) else "def"
    decos = "".join(f"{indent}@{ast.unparse(d)}\n" for d in f.decorator_list if _deco_ok())
    name = called or f.name
    one = f"{indent}{kw} {name}({', '.join(parts)}){ret}: ..."
    if len(one) <= width:
        return decos + one
    inner = "".join(f"{indent}    {p},\n" for p in parts)
    return decos + f"{indent}{kw} {name}(\n{inner}{indent}){ret}: ..."


def _params(f: ast.FunctionDef) -> dict[str, ast.expr]:
    a = f.args
    return {x.arg: x.annotation for x in a.posonlyargs + a.args + a.kwonlyargs if x.annotation is not None}


def attr_type(classes: list[ast.ClassDef], name: str) -> str | None:
    """The type to declare for attribute *name*, looking through the class and its bases in order."""
    return next((found for c in classes if (found := _type_in_body(c, name) or _type_in_methods(c, name))), None)


def _type_in_body(c: ast.ClassDef, name: str) -> str | None:
    """The type of an attribute written straight in the class body, a declared one first."""
    def named(t: ast.AST) -> bool:
        return isinstance(t, ast.Name) and mangled(c.name, t.id) == name
    for s in c.body:
        if isinstance(s, ast.AnnAssign) and named(s.target):
            return ast.unparse(s.annotation)
    value = next((s.value for s in c.body if isinstance(s, ast.Assign) and any(map(named, s.targets))), None)
    return None if value is None else _value_type(value, {}) or "Any"


def _type_in_methods(c: ast.ClassDef, name: str) -> str | None:
    """The type of an attribute the methods set on self, from a written type first, then from a value they give it."""
    def named(t: ast.AST) -> bool:
        return isinstance(t, ast.Attribute) and mangled(c.name, t.attr) == name

    def on_self(t: ast.AST) -> bool:
        return named(t) and isinstance(t.value, ast.Name) and t.value.id in ("self", "cls")
    inside = [(f, x) for f in c.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) for x in ast.walk(f)]
    declared = [x.annotation for _, x in inside if isinstance(x, ast.AnnAssign) and on_self(x.target)]
    if declared:
        return ast.unparse(declared[0])
    given = (_value_type(x.value, _params(f)) for f, x in inside if isinstance(x, ast.Assign) and any(map(on_self, x.targets)))
    if found := next(filter(None, given), None):
        return found
    set_somewhere = any(named(x) and isinstance(x.ctx, ast.Store) for f in c.body for x in ast.walk(f))
    return "Any" if set_somewhere else None


def _value_type(v: ast.expr, ps: dict[str, ast.expr]) -> str | None:
    if isinstance(v, ast.Name) and v.id in ps:
        return ast.unparse(ps[v.id])
    if isinstance(v, ast.Constant) and v.value is not None:
        return type(v.value).__name__
    if isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id == "cast" and v.args:
        return ast.unparse(v.args[0])
    return None


def _sig_names(f: ast.FunctionDef) -> set[str]:
    a = f.args
    nodes = [x.annotation for x in a.posonlyargs + a.args + a.kwonlyargs + [a.vararg, a.kwarg] if x and x.annotation]
    nodes += list(a.defaults) + [d for d in a.kw_defaults if d is not None]
    nodes += [f.returns] if f.returns else []
    nodes += [d for d in f.decorator_list if _deco_ok()]
    out = {x.id for n in nodes for x in ast.walk(n) if isinstance(x, ast.Name)}
    return out | string_annotation_names([f])


def block(moved: list[ast.FunctionDef], own: set[str], classes: list[ast.ClassDef], cls_name: str,
          selfish: set[str] = frozenset(), whole: bool = False) -> tuple[str, set[str], list[str]]:
    """Return the block text, the names it mentions, and what it couldn't find."""
    attrs, stubs, missing, names = [], [], [], set()
    for n in sorted(self_attrs(moved) - own):
        defs, home = _definitions(classes, n)
        for f in defs:
            # only the class itself has methods known to give back self, a base class's method of that name is another one
            text, used = _stub(f, n, cls_name, selfish if home is classes[0] else frozenset(), whole and n not in selfish)
            stubs.append(text)
            names |= used
        if defs:
            continue
        t = attr_type(classes, n)
        if t is None:
            missing.append(n)
            continue
        attrs.append(f"{_INDENT}{n}: {t}")
        names |= _names_in_type(ast.parse(t, mode="eval"))
    if not attrs and not stubs:
        return "", set(), missing
    text = (f"    if TYPE_CHECKING:\n        # for type checkers only, never runs: what these methods use from "
            f"{cls_name}.\n" + "".join(x + "\n" for x in attrs) + "".join("\n" + x + "\n" for x in stubs))
    return text, names, missing


def _definitions(classes: list[ast.ClassDef], name: str) -> tuple[list[ast.FunctionDef], ast.ClassDef | None]:
    """The definitions of method *name* in the first class that has it, and that class."""
    for c in classes:
        defs = [f for f in c.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and mangled(c.name, f.name) == name]
        if defs:
            return defs, c
    return [], None


def _stub(f: ast.FunctionDef, called: str, cls_name: str, selfish: set[str], whole: bool) -> tuple[str, set[str]]:
    """One method as a signature with no body, and the names that signature mentions."""
    gives_self = f.returns is None and f.name in selfish
    # in a helper that treats self as the whole class (forced), a method returning a new Self returns that class
    wide = whole and f.returns is not None and ast.unparse(f.returns).split(".")[-1] == "Self"
    names = _sig_names(f) | ({cls_name} if wide else set())
    if f.returns is None:
        names.add("Self" if gives_self else "Any")
    return signature(f, _INDENT, selfish=gives_self, returns=cls_name if wide else None, called=called), names


def _names_in_type(t: ast.AST) -> set[str]:
    """Every name a written type mentions, inside strings too."""
    return {x.id for x in ast.walk(t) if isinstance(x, ast.Name)} | _names_in_strings(t)


def _names_in_strings(t: ast.AST) -> set[str]:
    """Names inside the parts of a type written as strings, like "Table"."""
    out: set[str] = set()
    for c in ast.walk(t):
        if isinstance(c, ast.Constant) and isinstance(c.value, str):
            with contextlib.suppress(SyntaxError):
                out |= {x.id for x in ast.walk(ast.parse(c.value, mode="eval")) if isinstance(x, ast.Name)}
    return out


def string_annotation_names(fns: list[ast.FunctionDef]) -> set[str]:
    """Names inside annotations written as strings, like -> "Table"."""
    return set().union(*(_names_in_strings(t) for f in fns for x in ast.walk(f) if (t := _annotation(x)) is not None))


def _annotation(x: ast.AST) -> ast.expr | None:
    """The type written on a parameter, a variable or a function's return value."""
    if isinstance(x, (ast.arg, ast.AnnAssign)):
        return x.annotation
    return x.returns if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef)) else None
