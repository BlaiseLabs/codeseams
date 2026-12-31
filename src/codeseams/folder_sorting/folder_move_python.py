"""Work out how Python files move to other folders, and how every import of them must be written afterwards.

Imports, dotted uses such as shop.cart.total and names in the strings of tests change. A file Seams cannot follow with
certainty stays where it is, with the reason.
"""

from __future__ import annotations

import ast
import io
import keyword
import posixpath
import re
import tokenize
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from codeseams.applying.apply import git
from codeseams.folder_sorting.other_files import read_other
from codeseams.moves.move_paths import (
    canonical_name,
    from_spelling,
    module_names,
    path_parts,
    relative_spelling,
    renamed,
    resolve,
)
from codeseams.source_files import is_test_path

STAYS = {"__init__": "it is the folder's own file", "__main__": "Python runs it by its place", "conftest": "pytest finds it by its place",
         "setup": "Python's build tools run it by its place", "manage": "people run it by its place"}
_DJANGO = {"models", "admin", "apps"}
_PLACES = {"__file__", "__path__", "__package__"}
_FINDERS = {"iter_modules", "walk_packages"}
_LOADERS = {"import_module", "__import__", "patch", "setattr", "delattr", "getLogger"}
_NEVER_MOVES = "getLogger"  # a log is found by its name, so the name stays whatever happens to the file


@dataclass
class Facts:
    """What one Python file says about the project's modules, and the edits a move needs."""

    reached: list[tuple[str, str]] = field(default_factory=list)
    problems: dict[str, str] = field(default_factory=dict)
    edits: list[dict[str, Any]] = field(default_factory=list)
    marks: list[tuple[int, int]] = field(default_factory=list)  # where a moving file is named outside imports


class PythonProject:
    """The tracked Python files of a project and the dotted names that reach them."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.tracked = [path for path in git(root, "ls-files", "-z").split("\0") if path and (root / path).is_file()]
        self.code = [path for path in self.tracked if path.endswith(".py")]
        self.texts: dict[str, str] = {}
        self.trees: dict[str, ast.Module] = {}
        for path in self.code:
            try:
                self.texts[path] = _text(root / path)
                self.trees[path] = ast.parse(self.texts[path], filename=path)
            except (SyntaxError, ValueError, UnicodeDecodeError, OSError):
                continue
        self.known: dict[str, str] = {}
        for path in self.code:
            for name in sorted(module_names(root, path)):
                self.known.setdefault(name, path)
        self.bound = {path: _bound(tree, canonical_name(root, path)) for path, tree in self.trees.items() if path.endswith("__init__.py")}
        self._patterns: dict[tuple[tuple[str, str], ...], tuple[re.Pattern[str] | None, dict[str, str]]] = {}

    def submodule(self, base: str, name: str) -> str | None:
        """Return the file `base.name` is, or None when the package gives another thing by that name."""
        package = self.known.get(base)
        if package in self.bound and name in self.bound[package]:
            return None
        return self.known.get(f"{base}.{name}" if base else name)

    def names_of(self, moves: dict[str, str]) -> tuple[re.Pattern[str] | None, dict[str, str]]:
        """Return one pattern for the dotted names of all moving files. A name with no dot is too common to look for."""
        key = tuple(sorted(moves.items()))
        if key not in self._patterns:
            names = {name: path for path in moves if "." in (name := canonical_name(self.root, path))}
            longest = sorted(names, key=len, reverse=True)
            pattern = re.compile(rf"(?<![\w.])({'|'.join(map(re.escape, longest))})(?!\w)") if names else None
            self._patterns = {key: (pattern, names)}
        return self._patterns[key]

    def facts(self, path: str, moves: dict[str, str]) -> Facts:
        """Read one file. Its edits are those the moves need, and what it reaches must stay the same."""
        found = Facts()
        if path in self.trees:
            _Reader(self, path, moves, found).read()
        return found

    def write(self, path: str, edits: list[dict[str, Any]]) -> bytes:
        """Return the file with the edits put in, in the encoding it had."""
        data = (self.root / path).read_bytes()
        text, lines = self.texts[path], None
        for item in sorted(edits, key=lambda item: -item["start"]):
            text = text[:item["start"]] + item["new"] + text[item["end"]:]
        if b"\r\n" in data:
            lines = text.replace("\r\n", "\n").replace("\n", "\r\n")
        return (lines or text).encode(_encoding(data))


def _encoding(data: bytes) -> str:
    return tokenize.detect_encoding(io.BytesIO(data).readline)[0]


def _text(path: Path) -> str:
    data = path.read_bytes()
    return data.decode(_encoding(data)).replace("\r\n", "\n")


def _bound(tree: ast.Module, own: str) -> set[str]:
    """Return the names a package binds itself, which hide a file of the same name. Imports of its own files don't."""
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(item.id for target in targets for item in ast.walk(target) if isinstance(item, ast.Name))
        elif isinstance(node, ast.ImportFrom) and node.module and node.module != own:
            names.update(alias.asname or alias.name for alias in node.names)
    return names


class _Reader:
    """Read one file's imports, dotted uses and strings."""

    def __init__(self, project: PythonProject, path: str, moves: dict[str, str], found: Facts) -> None:
        self.project, self.path, self.moves, self.found = project, path, moves, found
        self.text = project.texts[path]
        self.starts = [0]
        for line in self.text.split("\n"):
            self.starts.append(self.starts[-1] + len(line) + 1)
        self.lines = self.text.split("\n")
        self.new_path = moves.get(path, path)
        self.test = is_test_path(Path(path))
        self.names: dict[str, str] = {}

    def read(self) -> None:
        """Go through the file, imports first, since they say what a dotted name stands for."""
        nodes = list(ast.walk(self.project.trees[self.path]))
        for node in nodes:
            if isinstance(node, ast.Import):
                self._plain(node)
            elif isinstance(node, ast.ImportFrom):
                self._from(node)
        inner = {id(node.value) for node in nodes if isinstance(node, ast.Attribute)}
        for node in nodes:
            if isinstance(node, ast.Attribute) and id(node) not in inner:
                self._chain(node)
        self._strings(nodes)

    def place(self, line: int, column: int) -> int:
        """Return the character a line and a UTF-8 column stand for."""
        text = self.lines[line - 1]
        return self.starts[line - 1] + (column if text.isascii() else len(text.encode()[:column].decode()))

    def _span(self, node: Any) -> tuple[int, int]:
        return self.place(node.lineno, node.col_offset), self.place(node.end_lineno, node.end_col_offset)

    def _edit(self, start: int, end: int, new: str, kind: str = "import", said: tuple[str, str] | None = None) -> None:
        old = self.text[start:end]
        if old != new:
            self.found.edits.append({"start": start, "end": end, "text": (said or (old, new))[0], "new": new, "kind": kind,
                                     "shown": (said or (old, new))[1]})

    def _reach(self, target: str, how: str) -> None:
        self.found.reached.append((how, target))

    def _cannot(self, target: str, why: str) -> None:
        self.found.problems.setdefault(target, f"{self.path} {why}")

    # import a.b.c

    def _plain(self, node: ast.Import) -> None:
        for alias in node.names:
            parts = alias.name.split(".")
            end = next((end for end in range(len(parts), 0, -1) if ".".join(parts[:end]) in self.project.known), 0)
            self.names[alias.asname or parts[0]] = alias.name if alias.asname else parts[0]
            if not end:
                continue
            target = self.project.known[".".join(parts[:end])]
            self._reach(target, "import")
            if target not in self.moves:
                continue
            new = renamed(alias.name, target, self.moves[target]) if end == len(parts) else None
            if new is None:
                self._cannot(target, "imports it in a way Seams could not rewrite")
                continue
            start = self.place(alias.lineno, alias.col_offset)
            kept = f"{new} as {alias.name}" if len(parts) == 1 and not alias.asname else new
            self._edit(start, start + len(alias.name), kept)

    # from a.b import c

    def _from(self, node: ast.ImportFrom) -> None:
        base = resolve(self.path, node.module, node.level)
        groups: dict[str, list[ast.alias]] = {}
        for alias in node.names:
            groups.setdefault(self._module_for(node, base, alias), []).append(alias)
        old = from_spelling(node.level, node.module or "")
        if set(groups) == {old}:
            return
        start, end = self._span(node)
        if len(groups) == 1:
            written = re.compile(r"from(\s*)([.\w\s\\]*?)(\s+)import\b").match(self.text, start)
            if written:
                gap = "" if written[1] else " "
                self._edit(written.start(2), written.end(2), gap + next(iter(groups)), said=(old, next(iter(groups))))
                return
        self._several(groups, start, end)

    def _module_for(self, node: ast.ImportFrom, base: str, alias: ast.alias) -> str:
        """Return how the module part must be written for one imported name."""
        old, project = from_spelling(node.level, node.module or ""), self.project
        sub = project.submodule(base, alias.name) if alias.name != "*" else None
        if sub:
            self.names[alias.asname or alias.name] = f"{base}.{alias.name}" if base else alias.name
        else:
            self._check_hidden(base, alias)
        target, leaves = sub or project.known.get(base), bool(node.level) and self.path in self.moves
        if target is None:
            return self._not_a_file(base, old) if leaves else old
        self._reach(target, f"from {alias.name}")
        if target not in self.moves and not leaves:
            return old
        return self._respelled(node, old, target, bool(sub))

    def _respelled(self, node: ast.ImportFrom, old: str, target: str, sub: bool) -> str:
        """Write the module part for a file's new place, relative or not as it was. *sub* means the file itself is imported."""
        parts = path_parts(self.moves.get(target, target))
        parts = parts[:-1] if sub else parts
        if node.level:
            return self._relative(".".join(parts))
        spelled = renamed(old, _as_file(target, sub), "/".join(parts) + "/__init__.py")
        if spelled is None:
            self._cannot(target, "imports it in a way Seams could not rewrite")
        return spelled or old

    def _check_hidden(self, base: str, alias: ast.alias) -> None:
        """Hold back a file whose name its package also gives to something else, when a file beside it imports that name."""
        package, hidden = self.project.known.get(base) or "", self.project.known.get(f"{base}.{alias.name}")
        if hidden and package.endswith("__init__.py") and self.path.startswith(posixpath.dirname(package) + "/"):
            self._cannot(hidden, "imports a name that is both this file and something its package passes on, so it could mean either")

    def _not_a_file(self, base: str, old: str) -> str:
        """Respell a relative import of a folder with no __init__.py. Anything else Seams could not find keeps the file in place."""
        if self._is_folder(base):
            return self._relative(base)
        self._cannot(self.path, "imports something beside it that Seams could not find")
        return old

    def _is_folder(self, dotted: str) -> bool:
        return (self.project.root / dotted.replace(".", "/")).is_dir()

    def _relative(self, dotted: str) -> str:
        return from_spelling(*relative_spelling(self.new_path, dotted))

    def _several(self, groups: dict[str, list[ast.alias]], start: int, end: int) -> None:
        """Write one import as several, since its names now live in different places. Comments are kept."""
        line_start = self.text.rfind("\n", 0, start) + 1
        indent, after = self.text[line_start:start], self.text[end:self.text.find("\n", end) if "\n" in self.text[end:] else None]
        written = []
        for module, aliases in groups.items():
            names = [f"{item.name} as {item.asname}" if item.asname else item.name for item in aliases]
            line = f"from {module} import {', '.join(names)}"
            if len(indent + line) > 100 and len(names) > 1:
                line = f"from {module} import (\n" + "".join(f"{indent}    {name},\n" for name in names) + f"{indent})"
            written.append(line)
        old = " ".join(self.text[start:end].split())
        shown = ". ".join(" ".join(line.split()) for line in written)
        if indent.strip() or after.lstrip().startswith(";"):
            self._edit(start, end, "; ".join(written), said=(old, shown))
            return
        inside = [f"{comment}\n{indent}" for comment in _comments(self.text[start:end])]
        trailing = f"  {after.strip()}" if after.strip().startswith("#") else ""
        self._edit(start, end, "".join(inside) + f"{trailing}\n{indent}".join(written), said=(old, shown))

    # shop.cart.total

    def _chain(self, node: ast.Attribute) -> None:
        """Follow a dotted use such as shop.cart.total to the file it goes through."""
        steps: list[ast.Attribute] = [node]
        while isinstance(steps[-1].value, ast.Attribute):
            steps.append(steps[-1].value)
        head = steps[-1].value
        if not isinstance(head, ast.Name) or head.id not in self.names:
            return
        dotted = self.names[head.id]
        for step in reversed(steps):
            before, dotted = dotted, f"{dotted}.{step.attr}"
            target = self.project.submodule(before, step.attr)
            if target and not target.endswith("__init__.py"):
                self._used(step, target, before, dotted)
                return
            if target is None and dotted not in self.project.known and not self._is_prefix(dotted):
                return

    def _used(self, step: ast.Attribute, target: str, before: str, dotted: str) -> None:
        """Respell the end of a dotted use that names a moving file."""
        self._reach(target, "use")
        if target not in self.moves:
            return
        begin, end = self._span(step)
        self.found.marks.append((begin, end))
        new = renamed(dotted, target, self.moves[target])
        if new is None or not new.startswith(f"{before}."):
            self._cannot(target, "uses it by its full dotted name")
        else:
            self._edit(self._span(step.value)[1], end, new[len(before):], "use")

    def _is_prefix(self, dotted: str) -> bool:
        return any(name.startswith(f"{dotted}.") for name in self.project.known)

    # "shop.cart"

    def _strings(self, nodes: list[ast.AST]) -> None:
        loads = {id(node.args[0]): _called(node) for node in nodes if isinstance(node, ast.Call) and node.args and _called(node) in _LOADERS}
        documentation = {id(node.body[0].value) for node in nodes
                         if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body
                         and isinstance(node.body[0], ast.Expr)}
        for node in nodes:
            if isinstance(node, ast.JoinedStr) and id(node) in loads:
                self._built(node)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in documentation:
                self._string(node, loads.get(id(node), ""))

    def _built(self, node: ast.JoinedStr) -> None:
        """Hold back every file a name that is put together while the program runs could stand for."""
        whole = ".*".join(re.escape(item.value) if isinstance(item, ast.Constant) else "" for item in node.values)
        pattern = re.compile(whole or ".*")
        for path in self.moves:
            if pattern.fullmatch(canonical_name(self.project.root, path)):
                self._cannot(path, "may load it by a name it builds while it runs")

    def _string(self, node: ast.Constant, called: str) -> None:
        if called == _NEVER_MOVES:
            return
        pattern, names = self.project.names_of(self.moves)
        for name in dict.fromkeys(pattern.findall(node.value)) if pattern else ():
            self._named(node, called, names[name], name)

    def _named(self, node: ast.Constant, called: str, path: str, name: str) -> None:
        if not self.test and not called:
            self._cannot(path, "names it in a string")
            return
        self._reach(path, "string")
        start, end = self._span(node)
        places = list(re.compile(rf"(?<![\w.]){re.escape(name)}(?!\w)").finditer(self.text, start, end))
        self.found.marks += [match.span() for match in places]
        new = renamed(name, path, self.moves[path])
        if new is None or not places:
            self._cannot(path, "names it in a string")
            return
        for match in places:
            if not any(item["start"] == match.start() for item in self.found.edits):
                self._edit(match.start(), match.end(), new, "mock" if called else "string")


def _called(node: ast.Call) -> str:
    called = node.func
    return called.attr if isinstance(called, ast.Attribute) else called.id if isinstance(called, ast.Name) else ""


def _as_file(target: str, sub: bool) -> str:
    """Return the path whose module the text before `import` names, which is the folder when a file is imported from it."""
    if not sub:
        return target
    folder = posixpath.dirname(target)
    if target.endswith("__init__.py"):
        folder = posixpath.dirname(folder)
    return f"{folder}/__init__.py" if folder else "__init__.py"


def _comments(text: str) -> list[str]:
    try:
        return [item.string for item in tokenize.generate_tokens(io.StringIO(text + "\n").readline) if item.type == tokenize.COMMENT]
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return []


def plan_python(project: PythonProject, wanted: dict[str, tuple[str, str]], plan: Any) -> None:
    """Add to the plan every Python move that is safe. *wanted* maps a file to its new folder and that folder's purpose."""
    home = {path: folder for path, (folder, _) in wanted.items() if path.endswith(".py")}
    if not home:
        return
    folders = _clear_names(project, home)
    home = {path: folders[folder] for path, folder in home.items()}
    _tests_beside(project, home)
    held = _held(project, home)
    while True:
        moves = {path: f"{folder}/{posixpath.basename(path)}" for path, folder in home.items() if path not in held}
        facts = {path: project.facts(path, moves) for path in project.trees}
        more = {target: why for item in facts.values() for target, why in item.problems.items() if target in moves}
        clash = _taken(project, moves)
        if not more and not clash:
            break
        held.update({**more, **clash})
    plan.stays.update(held)
    plan.moves.update(moves)
    plan.edits.update({path: item.edits for path, item in facts.items() if item.edits})
    purposes = {folders[folder]: purpose for folder, purpose in wanted.values() if folder in folders}
    for folder in {posixpath.dirname(new) for new in moves.values()}:
        plan.added.update(_openers(project, folder, purposes.get(folder, ""), moves))


def _openers(project: PythonProject, folder: str, purpose: str, moves: dict[str, str]) -> dict[str, str]:
    """Return the __init__.py a new folder needs, saying what the folder is for."""
    path = f"{folder}/__init__.py"
    if path in project.tracked or path in moves.values():
        return {}
    said = purpose.strip().replace("\\", "").replace('"""', "'''")
    return {path: f'"""{said}"""\n' if said else ""}


def _clear_names(project: PythonProject, home: dict[str, str]) -> dict[str, str]:
    """Return a name Python can import for each new folder, one nothing else beside it answers to."""
    chosen: dict[str, str] = {}
    for folder in sorted(set(home.values())):
        parent, _, last = folder.rpartition("/")
        name = re.sub(r"\W+", "_", last).strip("_").lower() or "files"
        name = f"{name}_" if keyword.iskeyword(name) or name[0].isdigit() else name
        place = f"{parent}/" if parent else ""
        opener = f"{place}__init__.py"
        stays = f"{place}{name}.py" in project.tracked and f"{place}{name}.py" not in home
        if stays or name in project.bound.get(opener, ()) or place + name in chosen.values():
            name = f"{name}_files"
        chosen[folder] = place + name
    return chosen


def _tests_beside(project: PythonProject, home: dict[str, str]) -> None:
    """Send a test such as test_cart.py along with the cart.py beside it."""
    for path in project.code:
        name = posixpath.basename(path).removesuffix(".py")
        owner = name.removeprefix("test_") if name.startswith("test_") else name.removesuffix("_test") if name.endswith("_test") else ""
        beside = posixpath.join(posixpath.dirname(path), f"{owner}.py")
        if owner and beside in home:
            home[path] = home[beside]


def _taken(project: PythonProject, moves: dict[str, str]) -> dict[str, str]:
    """Hold a file whose new place is taken, also by a folder of that name, since Python would only see one of the two."""
    there = {path for path in project.tracked if path not in moves}
    folders = {parent.as_posix() for path in there if path.endswith(".py") for parent in Path(path).parents}
    folders |= {posixpath.dirname(new) for new in moves.values()}
    held, seen = {}, set()
    for path, new in moves.items():
        if new in there or new in seen:
            held[path] = "a file of that name is already there"
        elif new.removesuffix(".py") in folders:
            held[path] = "a folder of that name is already there"
        else:
            seen.add(new)
    return held


def _held(project: PythonProject, home: dict[str, str]) -> dict[str, str]:
    """Say why each file that must stay has to, from the file itself and from everything that is not Python."""
    held = {path: why for path in home if (why := _own_reason(project, path))}
    for folder in {posixpath.dirname(path) for path in home}:
        why = _folder_reason(project, folder)
        if why:
            held.update({path: why for path in home if posixpath.dirname(path) == folder and path not in held})
    held.update({path: why for path, why in _started_by_path(project, home).items() if path not in held})
    for path, by in _named_by_path(project, [path for path in home if path not in held]).items():
        held.setdefault(path, f"{by} names it by its path")
    return held


def _own_reason(project: PythonProject, path: str) -> str:
    stem = posixpath.basename(path).removesuffix(".py")
    if path not in project.trees:
        return "Seams could not read it"
    if stem in STAYS:
        return STAYS[stem]
    if stem in _DJANGO and any(name in text for text in project.texts.values() for name in ("from django", "import django")):
        return "Django finds it by its name"
    for node in ast.walk(project.trees[path]):
        if isinstance(node, ast.Name) and node.id in _PLACES:
            return "it uses its own place on disk"
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "__name__":
            return "people can run it by its path"
    return ""


def _folder_reason(project: PythonProject, folder: str) -> str:
    """Say why no file of a folder may move, which is when something looks through the folder for files to load."""
    for path in project.trees:
        if posixpath.dirname(path) != folder:
            continue
        for node in ast.walk(project.trees[path]):
            if isinstance(node, (ast.Attribute, ast.Name)) and (node.attr if isinstance(node, ast.Attribute) else node.id) in _FINDERS:
                return f"{path} looks through the folder for files to load"
    return ""


def _started_by_path(project: PythonProject, home: dict[str, str]) -> dict[str, str]:
    """Find files outside any package that no other file imports. Those are what people start, and Python looks beside them."""
    loose = {path for path in home if posixpath.join(posixpath.dirname(path), "__init__.py") not in project.tracked}
    if not loose:
        return {}
    used = {target for path in project.trees if not is_test_path(Path(path)) for _, target in project.facts(path, {}).reached if target != path}
    return {path: "nothing imports it, so people may start it by its path" for path in loose - used if not is_test_path(Path(path))}


def _named_by_path(project: PythonProject, home: list[str]) -> dict[str, str]:
    """Find files that a config, a script or a string names by folder and name, or by dotted name outside Python."""
    if not home:
        return {}
    wanted: dict[str, list[str]] = {}
    for path in home:
        wanted.setdefault("/".join(path.removesuffix(".py").split("/")[-2:]), []).append(path)
        name = canonical_name(project.root, path)
        if "." in name:
            wanted.setdefault(name, []).append(path)
    pattern = re.compile(rf"(?<![\w.-])({'|'.join(map(re.escape, sorted(wanted, key=len, reverse=True)))})(?![\w-])")
    named: dict[str, str] = {}
    for path in project.tracked:
        found = {name for text in _outside_text(project, path) for name in pattern.findall(text)}
        # Dotted names inside Python are read with their meaning, not as text.
        named = {**{item: path for name in found if "/" in name or path not in project.trees for item in wanted[name]}, **named}
    return named


def _outside_text(project: PythonProject, path: str) -> list[str]:
    if path in project.trees:
        return [node.value for node in ast.walk(project.trees[path]) if isinstance(node, ast.Constant) and isinstance(node.value, str)
                and "/" in node.value and "\n" not in node.value.strip()]
    text = read_other(project.root, path)
    return [text] if text else []


def differences(before: PythonProject, after: PythonProject, moves: dict[str, str], path: str) -> list[str]:
    """Read the result afresh. Every import, dotted use and name in a test must lead to the same file as before."""
    new = moves.get(path, path)
    if new not in after.trees:
        return [f"{new} does not parse"]
    back = {now: old for old, now in moves.items()}
    old_facts = before.facts(path, moves).reached
    now_facts = after.facts(new, back).reached
    old_reached = sorted((how, moves.get(target, target)) for how, target in old_facts)
    if old_reached != sorted(now_facts):
        lost = sorted(set(old_reached) - set(now_facts))
        return [f"{new} no longer finds {lost[0][1]}" if lost else f"{new} finds something new"]
    if _bare(before.trees[path], before, path, moves) != _bare(after.trees[new], after, new, back):
        return [f"{new} changed in more than its imports"]
    return []


def _bare(tree: ast.Module, project: PythonProject, path: str, moves: dict[str, str]) -> str:
    """Write a file with every import and every reference to a moved file taken out, to compare all the rest."""
    text = project.texts[path]
    cuts = list(project.facts(path, moves).marks)
    reader = _Reader(project, path, {}, Facts())
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            cuts.append(reader._span(node))
    kept, at = [], 0
    for start, end in sorted(cuts):
        kept.append(text[at:max(at, start)])
        kept += _comments(text[max(at, start):end])
        at = max(at, end)
    return "".join("".join([*kept, text[at:]]).split())
