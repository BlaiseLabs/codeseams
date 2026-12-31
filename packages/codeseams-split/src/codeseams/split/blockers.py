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


def _test_files(path: Path) -> list[Path]:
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
    for t in _test_files(path):
        text = t.read_text(errors="replace")
        if leaf not in text:
            continue
        names = {leaf} | set(re.findall(rf"import\s+[\w.]*\b{re.escape(leaf)}\s+as\s+(\w+)", text))
        alt = "|".join(map(re.escape, sorted(names)))
        pats = [rf"(?:setattr|patch\.object|delattr)\(\s*(?:[\w.]*\.)?(?:{alt})\s*,\s*[\'\"](\w+)[\'\"]",
                rf"(?:patch|setattr|delattr)\(\s*[\'\"][\w.]*\b{re.escape(leaf)}\.(\w+)[\'\"]"]
        for p in pats:
            for m in re.finditer(p, text):
                out[m.group(1)].append(f"{t.name}:{text.count(chr(10), 0, m.start()) + 1}")
    # another module can share this file's name; keep only names this file really has
    here = set()
    for s in ast.parse(path.read_text()).body:
        for x in ast.walk(s) if not isinstance(s, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) else [s]:
            if isinstance(x, (ast.Import, ast.ImportFrom)):
                here |= {a.asname or a.name.split(".")[0] for a in x.names}
            elif isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store):
                here.add(x.id)
            elif isinstance(x, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                here.add(x.name)
    return {n: t for n, t in out.items() if n in here}


def _parents(node: ast.AST) -> dict:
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
    par, mine = _parents(d), me(d)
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
    path = repo / file
    text = path.read_text()
    tree = ast.parse(text)
    total = len(text.splitlines())
    patched = patched_names(path)
    mod_names = {n for s in tree.body for n in ([getattr(s, "name", "")] if hasattr(s, "name") else [])}
    classes = [c for c in tree.body if isinstance(c, ast.ClassDef)]
    big = [c for c in classes if (c.name in only if only else span(c) >= BIG_CLASS)]
    out = {"file": file, "lines": total, "tests_found": len(_test_files(path)), "swapped_names": patched, "classes": [],
           "long_functions": python_long(path)}
    free = forced = 0
    held = defaultdict(lambda: {"methods": 0, "lines": 0, "places": 0, "examples": []})
    for c in big:
        row = {"name": c.name, "lines": span(c), "methods": [], "free_lines": 0, "force_lines": 0}
        for name, defs in group_methods(c).items():
            r = reasons(defs, c, patched, mod_names, path.stem, rebound(tree))
            n = sum(span(d) for d in defs)
            kind = "free" if not r else "force" if set(r) <= set(FORCE) else "own" if "special" in r else "person"
            row["methods"].append({"name": name, "lines": n, "line": defs[0].lineno, "kind": kind, "reasons": r})
            if kind == "free":
                row["free_lines"] += n
            if kind == "force":
                row["force_lines"] += n
            for k in ({"special"} if "special" in r else r):
                h = held[k]
                h["methods"] += 1
                h["lines"] += n
                h["places"] += r[k]
                h["examples"].append((n, f"{c.name}.{name}"))
        free += row["free_lines"]
        forced += row["force_lines"]
        out["classes"].append(row)
    for h in held.values():
        h["examples"] = [e for _, e in sorted(h["examples"], reverse=True)[:3]]
    ms = [m for c in out["classes"] for m in c["methods"]]
    out["held"] = {k: held[k] for k in WHY if k in held}
    out["free_lines"], out["force_lines"] = free, forced
    out["person_lines"] = sum(m["lines"] for m in ms if m["kind"] == "person")
    out["outside_big_classes"] = total - sum(c["lines"] for c in out["classes"])
    out["after_free"], out["after_force"] = total - free, total - free - forced
    out["force_edits"] = {k: sum(m["reasons"].get(k, 0) for m in ms if m["kind"] == "force") for k in FORCE}
    if cover:
        j = json.loads(cover.read_text())["files"]
        hit = next((v for k, v in j.items() if (repo / file).as_posix().endswith(k) or k.endswith(file)), None)
        out["tests_reach_pct"] = round(hit["summary"]["percent_covered"]) if hit else 0
    out["stands_alone"] = stands_alone(repo, path) if big else []
    if len(out["stands_alone"]) < 2:  # one sign alone isn't enough to say so
        out["stands_alone"] = []
    out["verdict"], out["say"] = verdict(out)
    return out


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
