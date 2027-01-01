"""Work out, with no model, what holds each method of a big Python class in its file."""

from __future__ import annotations

import ast
import json
import re
from collections import defaultdict
from pathlib import Path

from codeseams.split.long_functions import python_long
from codeseams.split.reasons import FORCE, WHY
from codeseams.split.verdict import verdict

BIG_CLASS = 300  # a class under this is left alone


def test_files(path: Path) -> list[Path]:
    path = path.resolve()
    root = next((q for q in path.parents if (q / ".git").exists()), None) or \
        next((q for q in path.parents if (q / "pyproject.toml").exists()), path.parent)
    out = set()
    for pat in ("tests", "test", "testing"):
        for d in [root / pat, *root.glob(f"*/{pat}"), *root.glob(f"*/*/{pat}")]:
            if d.is_dir() and "node_modules" not in d.parts:
                out |= set(d.rglob("*.py"))
    return sorted(out | set(root.glob("test_*.py")))


def patched_names(path: Path) -> dict[str, list[str]]:
    """name -> the tests that swap it on this module, by module object, by dotted string, or through an alias."""
    leaf = path.stem if path.stem != "__init__" else path.parent.name
    out: dict[str, list[str]] = defaultdict(list)
    for test in test_files(path):
        for name, place in _swaps_in(test, leaf):
            out[name].append(place)
    # another module can share this file's name; keep only names this file really has
    here = _names_made_in(ast.parse(path.read_text()))
    return {n: t for n, t in out.items() if n in here}


def _swaps_in(test: Path, leaf: str) -> list[tuple[str, str]]:
    """every name one test file swaps on the module called *leaf*, with the place it does so"""
    text = test.read_text(errors="replace")
    if leaf not in text:
        return []
    names = {leaf} | set(re.findall(rf"import\s+[\w.]*\b{re.escape(leaf)}\s+as\s+(\w+)", text))
    alt = "|".join(map(re.escape, sorted(names)))
    pats = [rf"(?:setattr|patch\.object|delattr)\(\s*(?:[\w.]*\.)?(?:{alt})\s*,\s*[\'\"](\w+)[\'\"]",
            rf"(?:patch|setattr|delattr)\(\s*[\'\"][\w.]*\b{re.escape(leaf)}\.(\w+)[\'\"]"]
    pats.append(rf"^[ \t]*(?:[\w.]*\.)?(?:{alt})\.(\w+)[ \t]*=(?!=)")
    return [(m.group(1), f"{test.name}:{text.count(chr(10), 0, m.start()) + 1}") for p in pats for m in re.finditer(p, text, re.MULTILINE)]


def _names_made_in(tree: ast.Module) -> set[str]:
    """the names a file has at its top level, without looking inside its classes and functions"""
    defs = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    here: set[str] = set()
    for x in (x for s in tree.body for x in ([s] if isinstance(s, defs) else ast.walk(s))):
        if isinstance(x, (ast.Import, ast.ImportFrom)):
            here |= {a.asname or a.name.split(".")[0] for a in x.names}
        elif isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store):
            here.add(x.id)
        elif isinstance(x, defs):
            here.add(x.name)
    return here


def parents_of(node: ast.AST) -> dict:
    """each piece of code inside *node* -> the piece right around it"""
    return {ch: n for n in ast.walk(node) for ch in ast.iter_child_nodes(n)}


def me(d: ast.AST) -> str:
    """what a method calls its own object: cls in a class method, self anywhere else"""
    decos = {ast.unparse(x).split(".")[-1] for x in getattr(d, "decorator_list", [])}
    return "cls" if "classmethod" in decos else "self"


def code_root(repo: Path, file: str) -> tuple[Path, str]:
    """the folder Python has to look in for this file's package, and the file's dotted name from there"""
    top = (repo / file).parent
    while (top / "__init__.py").exists() and top != repo:
        top = top.parent
    return top, (repo / file).relative_to(top).with_suffix("").as_posix().replace("/", ".")


def is_cast_self(c: ast.AST, cls_name: str) -> bool:
    return (isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id == "cast" and len(c.args) == 2
            and isinstance(c.args[0], ast.Constant) and c.args[0].value in (cls_name, f"type[{cls_name}]")
            and isinstance(c.args[1], ast.Name) and c.args[1].id in ("self", "cls"))


def self_places(d: ast.AST, cls_name: str) -> list[ast.Name]:
    """each bare `self` used as a value, apart from a plain `return self` that a helper can type"""
    r = getattr(d, "returns", None)
    ok = r is None or (isinstance(r, ast.Name) and r.id in (cls_name, "Self")) or \
        (isinstance(r, ast.Constant) and r.value == cls_name)
    par, mine = parents_of(d), me(d)
    out = []
    for x in ast.walk(d):
        if not (isinstance(x, ast.Name) and x.id == mine):
            continue
        p = par.get(x)
        if isinstance(p, (ast.Attribute, ast.Subscript)) and p.value is x:
            continue
        if (isinstance(p, ast.Return) and ok) or (isinstance(p, ast.Call) and p.func is x and mine == "self") or is_cast_self(p, cls_name):
            continue
        out.append(x)
    return out


def swapped_places(d: ast.AST, patched) -> list[ast.Name]:
    return [x for x in ast.walk(d) if isinstance(x, ast.Name) and x.id in patched and isinstance(x.ctx, ast.Load)]


def rebound(tree: ast.AST) -> set[str]:
    """names of this file that some function sets again while running (`global x`). An import of one is a stale copy."""
    return {n for x in ast.walk(tree) if isinstance(x, ast.Global) for n in x.names}


def _own_locals(d: ast.AST) -> set[str]:
    """names the method makes for itself, so they aren't the file's"""
    glob = rebound(d)
    return ({x.id for x in ast.walk(d) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store)} |
            {x.arg for x in ast.walk(d) if isinstance(x, ast.arg)}) - glob


def tied_to_file(d: ast.AST, again: set[str] = frozenset()) -> int:
    """places that mean something else in another file: `global x`, __name__, __file__, or a value that gets reset"""
    names = {"__name__", "__file__"} | (set(again) - _own_locals(d))
    return sum(isinstance(x, ast.Global) or isinstance(x, ast.Name) and x.id in names for x in ast.walk(d))


def is_private(name: str) -> bool:
    return name.startswith("__") and not name.endswith("__")


def mangled(cls_name: str, name: str) -> str:
    """the name Python really stores: __x in class Table is _Table__x"""
    return f"_{cls_name.lstrip('_')}{name}" if is_private(name) and cls_name.strip("_") else name


def private_places(d: ast.AST) -> list[ast.Attribute]:
    return [x for x in ast.walk(d) if isinstance(x, ast.Attribute) and is_private(x.attr)]


def private_globals(d: ast.AST) -> int:
    """a private name that isn't an attribute and isn't made inside the method, or a class inside the method"""
    made = {x.id for x in ast.walk(d) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store)} | \
        {x.arg for x in ast.walk(d) if isinstance(x, ast.arg)} | \
        {x.name for x in ast.walk(d) if x is not d and isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef))}
    out = sum(isinstance(x, ast.Name) and is_private(x.id) and x.id not in made for x in ast.walk(d))
    out += sum(isinstance(x, (ast.keyword, ast.arg)) and is_private(x.arg or "") for x in ast.walk(d))
    return out + (sum(isinstance(x, ast.ClassDef) for x in ast.walk(d)) if private_places(d) else 0)


def file_places(d: ast.AST, again: set[str] = frozenset()) -> tuple[list[ast.Global], list[ast.Name]]:
    """each `global` line, and every use of the names it lists, plus __name__ and __file__"""
    stmts = [x for x in ast.walk(d) if isinstance(x, ast.Global)]
    names = {n for s in stmts for n in s.names} | {"__name__", "__file__"} | (set(again) - _own_locals(d))
    return stmts, [x for x in ast.walk(d) if isinstance(x, ast.Name) and x.id in names]


def reasons(defs: list, cls: ast.ClassDef, patched, module_names: set[str] = frozenset(), orig_mod: str = "", again: set[str] = frozenset()) -> dict[str, int]:
    """reason -> number of places, over every definition with this method's name (a getter and its setter, say)"""
    out: dict[str, int] = {}
    name = defs[0].name
    if name.startswith("__") and name.endswith("__"):
        out["special"] = 1
    body_names = {t.id for s in cls.body if isinstance(s, (ast.Assign, ast.AnnAssign))
                  for t in (s.targets if isinstance(s, ast.Assign) else [s.target]) if isinstance(t, ast.Name)}
    for d in defs:
        def add(k, n):
            if n:
                out[k] = out.get(k, 0) + n
        add("super", sum(isinstance(x, ast.Call) and isinstance(x.func, ast.Name) and x.func.id == "super" and not x.args
                         or isinstance(x, ast.Name) and x.id == "__class__" for x in ast.walk(d)))
        add("private", is_private(name) + len(private_places(d)))
        add("private_global", private_globals(d))
        add("globals_call", sum(isinstance(x, ast.Name) and x.id == "globals" for x in ast.walk(d)))
        built = [*d.decorator_list, *d.args.defaults, *[k for k in d.args.kw_defaults if k is not None]]
        add("class_names", len({x.id for b in built for x in ast.walk(b) if isinstance(x, ast.Name)}
                               & body_names - set(module_names)))
        add("own_file", tied_to_file(d, again))
        add("swapped", len(swapped_places(d, patched)))
        add("name_taken", bool(out.keys() & {"swapped", "own_file"}) and
            any(isinstance(x, ast.Name) and x.id == orig_mod or isinstance(x, ast.arg) and x.arg == orig_mod for x in ast.walk(d)))
        places = len(self_places(d, cls.name))
        add("hands_self", places)
        add("own_type", bool(places and d.returns is not None and ast.unparse(d.returns).split(".")[-1] == "Self"))
    return out


def group_methods(cls: ast.ClassDef) -> dict[str, list]:
    ms: dict[str, list] = {}
    for m in cls.body:
        if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)):
            ms.setdefault(m.name, []).append(m)
    return ms


def span(n: ast.AST) -> int:
    first = min([n.lineno] + [d.lineno for d in getattr(n, "decorator_list", [])])
    return n.end_lineno - first + 1


def analyse(repo: Path, file: str, only: list[str] = (), cover: Path | None = None) -> dict:
    """Report on one file: its big classes, what holds each method in place, and how small a split could make it."""
    path = repo / file
    text = path.read_text()
    tree = ast.parse(text)
    total = len(text.splitlines())
    patched = patched_names(path)
    big = [c for c in tree.body if isinstance(c, ast.ClassDef) and (c.name in only if only else span(c) >= BIG_CLASS)]
    out = {"file": file, "lines": total, "tests_found": len(test_files(path)), "swapped_names": patched,
           "classes": [_class_row(c, tree, patched, path.stem) for c in big], "long_functions": python_long(path)}
    ms = [m for c in out["classes"] for m in c["methods"]]
    free, forced = (sum(c[key] for c in out["classes"]) for key in ("free_lines", "force_lines"))
    out["held"] = _held(out["classes"])
    out["free_lines"], out["force_lines"] = free, forced
    out["person_lines"] = sum(m["lines"] for m in ms if m["kind"] == "person")
    out["outside_big_classes"] = total - sum(c["lines"] for c in out["classes"])
    out["after_free"], out["after_force"] = total - free, total - free - forced
    out["force_edits"] = {k: sum(m["reasons"].get(k, 0) for m in ms if m["kind"] == "force") for k in FORCE}
    if cover:
        out["tests_reach_pct"] = _tests_reach(repo, file, cover)
    if not big and (loose := _loose(repo, file)):
        out |= {"loose": loose, "held": loose["held"], "after_free": total - loose["lines"], "after_force": total - loose["lines"]}
    signs = stands_alone(repo, path) if big else []
    out["stands_alone"] = signs if len(signs) >= 2 else []  # one sign alone isn't enough to say so
    out["verdict"], out["say"] = verdict(out)
    return out


def _loose(repo: Path, file: str) -> dict | None:
    """What a file with no big class could give up in loose functions and values."""
    from codeseams.split.loose import loose_report

    return loose_report(repo, file)


def _class_row(cls: ast.ClassDef, tree: ast.Module, patched: dict[str, list[str]], orig_mod: str) -> dict:
    """one big class: each method with what holds it, and how many lines could leave freely or by force"""
    module_names, again = {s.name for s in tree.body if hasattr(s, "name")}, rebound(tree)
    methods = []
    for name, defs in group_methods(cls).items():
        why = reasons(defs, cls, patched, module_names, orig_mod, again)
        methods.append({"name": name, "lines": sum(span(d) for d in defs), "line": defs[0].lineno, "kind": _kind(why),
                        "reasons": why})
    lines = {kind: sum(m["lines"] for m in methods if m["kind"] == kind) for kind in ("free", "force")}
    return {"name": cls.name, "lines": span(cls), "methods": methods, "free_lines": lines["free"], "force_lines": lines["force"]}


def _kind(why: dict[str, int]) -> str:
    """who can move a method held by these reasons"""
    if not why:
        return "free"
    if set(why) <= set(FORCE):
        return "force"
    return "own" if "special" in why else "person"


def _held(classes: list[dict]) -> dict[str, dict]:
    """reason -> how much it holds in place, with the three longest methods as examples"""
    held: dict[str, dict] = {}
    for cls, m in ((c, m) for c in classes for m in c["methods"]):
        for k in ({"special"} if "special" in m["reasons"] else m["reasons"]):
            h = held.setdefault(k, {"methods": 0, "lines": 0, "places": 0, "examples": []})
            h["methods"] += 1
            h["lines"] += m["lines"]
            h["places"] += m["reasons"][k]
            h["examples"].append((m["lines"], f"{cls['name']}.{m['name']}"))
    for h in held.values():
        h["examples"] = [e for _, e in sorted(h["examples"], reverse=True)[:3]]
    return {k: held[k] for k in WHY if k in held}


def _tests_reach(repo: Path, file: str, cover: Path) -> int:
    """how much of the file the tests run, in percent, from a coverage report"""
    files = json.loads(cover.read_text())["files"]
    hit = next((v for k, v in files.items() if (repo / file).as_posix().endswith(k) or k.endswith(file)), None)
    return round(hit["summary"]["percent_covered"]) if hit else 0


def stands_alone(repo: Path, path: Path) -> list[str]:
    """Signs that this file is used on its own, so code moved to a file beside it would not be found."""
    why = []
    if not (path.parent / "__init__.py").exists():
        why.append("it isn't inside a package, so files beside it can't be imported as part of one")
        for md in repo.glob("README*.md"):
            t = md.read_text(errors="replace")
            m = re.search(rf"[^\n]*(?:download|install|copy|select)[^\n]*{re.escape(path.name)}[^\n]*", t, re.IGNORECASE)
            if m:
                why.append(f"{md.name} tells people to handle it as one file (\"...{m.group(0)[max(0, m.group(0).find(path.name) - 45):][:90].strip()}...\")")
                break
    mine = path.read_bytes()
    twins = [p for p in repo.rglob(path.name) if p != path and p.is_file() and not p.is_symlink()
             and p.stat().st_size == len(mine) and p.read_bytes() == mine]
    if twins:
        why.append(f"an identical copy ships at {twins[0].relative_to(repo)}")
    return why
