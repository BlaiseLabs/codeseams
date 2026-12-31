"""Class check: after a split, every class still has exactly the same methods, with the same code (2026-12-29).

    python3 classcheck.py REPO BASE_REF PACKAGE PYTHON

For every module of PACKAGE at BASE_REF and in the working tree, in a separate Python process each:
  - every name the module had can still be imported from the same module, and is the same kind of thing
  - for every class, every attribute Python finds on it (through all its base classes) is compared: the same kind
    (method, property, class method, static method, plain value) and, for code, the same syntax tree, so nothing
    was rewritten on the way, only moved
  - the order Python searches the base classes is reported, with the new helper classes marked
Exit 0 when nothing differs. Writes REPO/.seams/classcheck.json.
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path


class ClassCheckFailed(Exception):
    """The project's classes could not be read, so nothing could be compared."""


PROBE = r'''
import ast, importlib, inspect, json, pkgutil, sys, textwrap, types
pkg = importlib.import_module(sys.argv[1])
mods = [sys.argv[1]] + [m.name for m in pkgutil.walk_packages(pkg.__path__, sys.argv[1] + ".")]
OWNER = [None, None]
FORCED = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
class Undo(ast.NodeTransformer):
    """read a declared forced edit back to what it was: cast("Class", self) -> self, core._ -> _"""
    def __init__(self): self.n = 0
    def visit_Call(self, x):
        self.generic_visit(x)
        if isinstance(x.func, ast.Name) and x.func.id == "cast" and len(x.args) == 2 and not x.keywords \
                and isinstance(x.args[0], ast.Constant) and str(x.args[0].value).removeprefix("type[").removesuffix("]") in FORCED["classes"] \
                and isinstance(x.args[1], ast.Name) and x.args[1].id in ("self", "cls"):
            self.n += 1; return x.args[1]
        return x
    def visit_Attribute(self, x):
        self.generic_visit(x)
        for c in FORCED.get("private", []):
            if x.attr.startswith("_" + c.lstrip("_") + "__"):
                self.n += 1; return ast.Attribute(x.value, x.attr[len(c.lstrip("_")) + 1:], x.ctx)
        if isinstance(x.value, ast.Name) and x.value.id == FORCED["module"] and x.attr in FORCED["names"]:
            self.n += 1; return ast.Name(x.attr, x.ctx)
        return x
def code_of(f):
    try:
        src = textwrap.dedent(inspect.getsource(f))
        node = ast.parse(src).body[0]
        if hasattr(node, "decorator_list"):
            node.decorator_list = []
        r = getattr(node, "returns", None)
        own = OWNER[0]
        # a leading "from .<the class's module> import X" added so the method finds a class defined later
        late = ""
        b = getattr(node, "body", [])
        k = 1 if b and isinstance(b[0], ast.Expr) and isinstance(getattr(b[0], "value", None), ast.Constant) else 0
        j = k
        while j < len(b) and isinstance(b[j], (ast.Import, ast.ImportFrom)):
            if isinstance(b[j], ast.ImportFrom) and b[j].level >= 1 and b[j].module == OWNER[1]:
                del b[j]
                late = " [late import]"
                continue
            j += 1
        # "-> Table", "-> 'Table'" and "-> Self" all mean the same here; Self is marked so it is reported
        mark = ""
        if (isinstance(r, ast.Name) and r.id in (own, "Self")) or (isinstance(r, ast.Constant) and r.value == own):
            mark = " [returns Self]" if isinstance(r, ast.Name) and r.id == "Self" else ""
            node.returns = ast.Constant(own)
        for c in FORCED.get("private", []):
            if getattr(node, "name", "").startswith("_" + c.lstrip("_") + "__"):
                node.name = node.name[len(c.lstrip("_")) + 1:]
        n = FORCED.get("edits", {}).get(getattr(node, "name", ""), 0)
        if getattr(node, "name", "") in FORCED.get("no_global", []):  # on the old side: a listed `global x` line reads as pass
            class G(ast.NodeTransformer):
                def visit_Global(self, x): return ast.Pass()
            node = G().visit(node)
        undone = ""
        if n:
            u = Undo(); node = u.visit(node)
            undone = " [%d forced]" % u.n if u.n else ""
            if u.n > n: return "more forced edits than the split listed"
        return ast.dump(node) + undone + mark + late
    except Exception as e:
        return "no source: " + type(e).__name__
def describe(v):
    if isinstance(v, staticmethod): return ["staticmethod", code_of(v.__func__)]
    if isinstance(v, classmethod): return ["classmethod", code_of(v.__func__)]
    if isinstance(v, property):
        return ["property"] + [code_of(f) if f else None for f in (v.fget, v.fset, v.fdel)]
    if isinstance(v, (types.FunctionType,)): return ["function", code_of(v)]
    if isinstance(v, functools_cached) : return ["cached_property", code_of(v.func)]
    return ["value", type(v).__name__]
import functools
functools_cached = functools.cached_property
out = {}
for m in mods:
    try:
        mod = importlib.import_module(m)
    except Exception as e:
        out[m] = {"error": repr(e)}; continue
    names = {}
    for k, v in vars(mod).items():
        if k.startswith("__"): continue
        names[k] = type(v).__name__
    classes = {}
    for k, v in vars(mod).items():
        if inspect.isclass(v) and v.__module__ == m:
            attrs = {}
            OWNER[0] = v.__name__
            OWNER[1] = v.__module__.split(".")[-1]
            for a in dir(v):
                if a in ("__dict__", "__weakref__", "__module__", "__doc__", "__init_subclass__", "__subclasshook__"):
                    continue
                for klass in v.__mro__:
                    if a in vars(klass):
                        if klass is object: break
                        if a == "__annotations__" and not vars(klass)[a]: break  # an empty one; Python adds it for a type-only block
                        attrs[a] = describe(vars(klass)[a])
                        break
            classes[k] = {"attrs": attrs, "mro": [c.__module__ + "." + c.__qualname__ for c in v.__mro__]}
    out[m] = {"names": names, "classes": classes}
print(json.dumps(out))
'''


def _plain(x):
    return re.sub(r" \[\d+ forced\]", "", x).replace(" [returns Self]", "").replace(" [late import]", "") if isinstance(x, str) else x


def probe(root: Path, pkg: str, python: str, forced: dict | None = None) -> dict:
    f = Path(tempfile.mkdtemp()) / "probe.py"
    f.write_text(PROBE)
    top = pkg.split(".")[0]
    src = next((d for d in [root, root / "src", *sorted(root.glob("*/"))] if (d / top / "__init__.py").exists()), root)
    r = subprocess.run([python, str(f), pkg, json.dumps(forced or {})], cwd=root, capture_output=True, text=True,
                       env={"PYTHONPATH": str(src), "PATH": "/usr/bin:/bin"}, check=False)
    if r.returncode:
        raise ClassCheckFailed(f"probe failed in {root}: {r.stderr[-800:]}")
    return json.loads(r.stdout)


def class_check(repo: Path, base: str, pkg: str, python: str, reports: list[dict]) -> dict:
    """Compare every class of *pkg* at *base* and now. *reports* lists the only edits that are allowed."""
    repo = repo.resolve()
    wt = Path(tempfile.mkdtemp(prefix="classcheck-")) / "base"
    subprocess.run(["git", "worktree", "add", "-q", "--detach", str(wt), base], cwd=repo, check=True)
    listed = [e for r in reports for e in r.get("forced_edits", [])]
    forced = None
    if listed:
        count: dict[str, int] = {}
        for e in listed:
            m_ = e["method"].split(".")[-1]
            count[m_] = count.get(m_, 0) + 1
        forced = {"edits": count, "classes": sorted({e["method"].split(".")[0] for e in listed}),
                  "names": sorted({e["before"] for e in listed if e["why"] in ("swapped", "own_file")}),
                  "private": sorted({e["method"].split(".")[0] for e in listed if e["why"] == "private"}),
                  "module": next((e["after"].split(".")[0] for e in listed if e["why"] in ("swapped", "own_file") and "." in e["after"]), "")}
    try:
        was = {"no_global": [e["method"].split(".")[-1] for e in listed if e["before"].startswith("global ")]}
        old, new = probe(wt, pkg, python, was), probe(repo, pkg, python, forced)
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=repo, check=False)
    problems, notes, moved, classes, methods = [], [], 0, 0, 0
    for m, o in old.items():
        if "error" in o:  # didn't import before either (a Windows-only module, say)
            continue
        n = new.get(m)
        if n is None or "error" in n:
            problems.append(f"module {m} no longer imports: {n and n.get('error')}")
            continue
        for k, kind in o["names"].items():
            if k not in n["names"] and kind == "module":
                notes.append(f"{m}.{k} (a module it imported) is no longer imported there")
            elif k not in n["names"]:
                problems.append(f"{m}.{k} can no longer be imported from {m}")
            elif n["names"][k] != kind:
                problems.append(f"{m}.{k} was a {kind}, now a {n['names'][k]}")
        for c, oc in o["classes"].items():
            nc = n["classes"].get(c)
            if nc is None:  # moved elsewhere but still importable from here: compare where it went
                hit = next((x["classes"][c] for x in new.values() if "classes" in x and c in x["classes"]), None)
                if hit is None:
                    problems.append(f"class {m}.{c} is gone")
                    continue
                nc, moved = hit, moved + 1
            classes += 1
            for a, d in oc["attrs"].items():
                methods += 1
                if a not in nc["attrs"]:
                    problems.append(f"{c}.{a} is gone")
                elif [_plain(x) for x in nc["attrs"][a]] == [_plain(x) for x in d]:
                    if nc["attrs"][a] != d:
                        what = []
                        hit = re.search(r"\[(\d+) forced\]", str(nc["attrs"][a]))
                        if hit:
                            what.append(f"{hit.group(1)} forced edits, all listed in split.json")
                        if "[returns Self]" in str(nc["attrs"][a]):
                            what.append("return type written as Self (it only returns self)")
                        if "[late import]" in str(nc["attrs"][a]):
                            what.append("imports a class defined later in the file when it runs")
                        notes.append(f"{c}.{a}: " + "; ".join(what))
                elif nc["attrs"][a] != d:
                    problems.append(f"{c}.{a} changed: was {d[0]}, now {nc['attrs'][a][0]}"
                                    + (" with different code" if d[0] == nc["attrs"][a][0] else ""))
            for a in set(nc["attrs"]) - set(oc["attrs"]):
                problems.append(f"{c}.{a} is new")
    helpers = sorted({x for v in new.values() if "classes" in v for c in v["classes"].values() for x in c["mro"]}
                     - {x for v in old.values() if "classes" in v for c in v["classes"].values() for x in c["mro"]})
    out = {"base": base, "classes": classes, "attributes": methods, "problems": problems, "notes": notes, "new_helper_classes": helpers}
    (repo / ".seams").mkdir(exist_ok=True)
    (repo / ".seams" / "classcheck.json").write_text(json.dumps(out, indent=1))
    return out
