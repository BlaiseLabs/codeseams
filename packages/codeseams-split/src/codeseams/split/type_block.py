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

from codeseams.split.blockers import mangled, me

KEEP_DECOS = {"property", "classmethod", "staticmethod", "overload", "typing.overload", "abstractmethod"}


def _is(name: str):
    return lambda x: isinstance(x, ast.Name) and x.id == name


def self_attrs(fns: list[ast.AST]) -> set[str]:
    """self.x names, plus the special methods that self[k], len(self), `for _ in self`, `in self` and `with self` use."""
    out = {x.attr for f in fns for x in ast.walk(f) if isinstance(x, ast.Attribute) and _is(me(f))(x.value)}
    for f in fns:
        _is_self = _is(me(f))
        for x in ast.walk(f):
            if isinstance(x, ast.Subscript) and _is_self(x.value):
                out.add({ast.Load: "__getitem__", ast.Store: "__setitem__", ast.Del: "__delitem__"}[type(x.ctx)])
            elif isinstance(x, (ast.For, ast.comprehension)) and _is_self(x.iter):
                out.add("__iter__")
            elif isinstance(x, ast.Call) and isinstance(x.func, ast.Name) and x.func.id == "len" and x.args and _is_self(x.args[0]):
                out.add("__len__")
            elif isinstance(x, ast.Compare) and any(isinstance(o, (ast.In, ast.NotIn)) for o in x.ops) and any(_is_self(c) for c in x.comparators):
                out.add("__contains__")
            elif isinstance(x, ast.withitem) and _is_self(x.context_expr):
                out |= {"__enter__", "__exit__"}
    return out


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
    for c in classes:
        for s in c.body:
            if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name) and mangled(c.name, s.target.id) == name:
                return ast.unparse(s.annotation)
        for s in c.body:
            if isinstance(s, ast.Assign) and any(isinstance(t, ast.Name) and mangled(c.name, t.id) == name for t in s.targets):
                return _value_type(s.value, {}) or "Any"
        found = None
        for f in c.body:
            if not isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            ps = _params(f)
            for x in ast.walk(f):
                if isinstance(x, ast.AnnAssign) and isinstance(x.target, ast.Attribute) and mangled(c.name, x.target.attr) == name \
                        and isinstance(x.target.value, ast.Name) and x.target.value.id in ("self", "cls"):
                    return ast.unparse(x.annotation)
                if isinstance(x, ast.Assign) and found is None:
                    for t in x.targets:
                        if isinstance(t, ast.Attribute) and mangled(c.name, t.attr) == name and isinstance(t.value, ast.Name) \
                                and t.value.id in ("self", "cls"):
                            found = _value_type(x.value, ps)
        if found:
            return found
        if any(isinstance(x, ast.Attribute) and mangled(c.name, x.attr) == name and isinstance(x.ctx, ast.Store)
               for f in c.body for x in ast.walk(f)):
            return "Any"
    return None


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
    need = sorted(self_attrs(moved) - own)
    attrs, defs_out, missing, names = [], [], [], set()
    ind = "        "
    for n in need:
        defs = []
        for c in classes:
            defs = [f for f in c.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and mangled(c.name, f.name) == n]
            if defs:
                break
        if defs:
            for f in defs:
                sf = f.returns is None and f.name in selfish and c is classes[0]
                # in a helper that treats self as the whole class (forced), a method returning a new Self returns that class
                wide = whole and f.returns is not None and n not in selfish and ast.unparse(f.returns).split(".")[-1] == "Self"
                defs_out.append(signature(f, ind, selfish=sf, returns=cls_name if wide else None, called=n))
                if wide:
                    names.add(cls_name)
                names |= _sig_names(f) | ({"Self"} if sf else set() if f.returns else {"Any"})
            continue
        t = attr_type(classes, n)
        if t is None:
            missing.append(n)
            continue
        attrs.append(f"{ind}{n}: {t}")
        names |= {x.id for x in ast.walk(ast.parse(t, mode="eval")) if isinstance(x, ast.Name)}
        names |= string_annotation_names_expr(t)
    if not attrs and not defs_out:
        return "", set(), missing
    text = (f"    if TYPE_CHECKING:\n        # for type checkers only, never runs: what these methods use from "
            f"{cls_name}.\n" + "".join(x + "\n" for x in attrs) + "".join("\n" + x + "\n" for x in defs_out))
    return text, names, missing


def string_annotation_names_expr(t: str) -> set[str]:
    out = set()
    for c in ast.walk(ast.parse(t, mode="eval")):
        if isinstance(c, ast.Constant) and isinstance(c.value, str):
            try:
                out |= {x.id for x in ast.walk(ast.parse(c.value, mode="eval")) if isinstance(x, ast.Name)}
            except SyntaxError:
                pass
    return out


def string_annotation_names(fns: list[ast.FunctionDef]) -> set[str]:
    """Names inside annotations written as strings, like -> "Table"."""
    out: set[str] = set()
    for f in fns:
        anns = [a.annotation for a in ast.walk(f) if isinstance(a, ast.arg) and a.annotation is not None]
        anns += [x.returns for x in ast.walk(f) if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef)) and x.returns]
        anns += [x.annotation for x in ast.walk(f) if isinstance(x, ast.AnnAssign)]
        for a in anns:
            for c in ast.walk(a):
                if isinstance(c, ast.Constant) and isinstance(c.value, str):
                    try:
                        out |= {x.id for x in ast.walk(ast.parse(c.value, mode="eval")) if isinstance(x, ast.Name)}
                    except SyntaxError:
                        pass
    return out
