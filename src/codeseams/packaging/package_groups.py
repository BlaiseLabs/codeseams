"""Find files that could leave together as a package though no folder holds just them.

Files belong together when they share a folder or the first word of their name. From each such family Seams keeps the files
that need little from the rest, and adds what those need. A file two groups need goes to one of them or gets its own group.
"""

from __future__ import annotations

import posixpath
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

from codeseams.package_map.package_text import code_lines
from codeseams.packaging.package_index import STDLIB, Ref, SourceIndex, is_test_path, references
from codeseams.packaging.package_js import PackageScan
from codeseams.packaging.packages import used_names

SMALLEST = 300  # lines of its own a group needs to be worth a package
SHARED_ALONE = 100  # lines a shared piece needs to be a group of its own
MOST_BORROWED = 1.25  # lines a family may borrow for each line of its own
MOST = 0.6  # a group holding more of the project than this is the project
FOREIGN, BORROWED = 2, 8  # files a member may need from other families, and in all
LOOSE = 10  # files directly in one folder before the first word of their names counts
WRAPPERS = ("src", "lib", "app", "packages")
_WORDS = re.compile(r"[_\-.]|(?<=[a-z0-9])(?=[A-Z])")


@dataclass
class Group:
    """Files that could be one package, where they would live, and what they need besides themselves."""

    name: str
    folder: str
    files: list[str]
    lines: int
    language: str
    moves: dict[str, list[str]]
    used_by: int = 0
    needs: list[str] = field(default_factory=list)
    third_party: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)

    def as_json(self) -> dict[str, object]:
        """Return the group as plain data."""
        return {"name": self.name, "language": self.language, "folder": self.folder, "files": self.files, "lines": self.lines,
                "moves": self.moves, "used_by": self.used_by, "needs_groups": self.needs, "third_party": self.third_party,
                "public_names": self.names}


class Code:
    """The code files of one language, how long each is and which others each one uses. Tests are left out."""

    def __init__(self, lines: dict[str, int], uses: dict[str, set[str]], language: str) -> None:
        self.lines, self.language = lines, language
        self.uses = {path: {item for item in uses.get(path, ()) if item in lines and item != path} for path in lines}
        self.total = sum(lines.values())
        self._needs: dict[str, set[str]] = {}

    def size(self, files: set[str]) -> int:
        """Return the lines of these files together."""
        return sum(self.lines[path] for path in files)

    def needs(self, path: str) -> set[str]:
        """Return the file with everything it uses, all the way down."""
        if path not in self._needs:
            seen, todo = {path}, [path]
            while todo:
                fresh = self.uses[todo.pop()] - seen
                seen |= fresh
                todo += fresh
            self._needs[path] = seen
        return self._needs[path]


def find_groups(code: Code) -> list[Group]:
    """Return the groups, the largest first."""
    if not code.total:
        return []
    families = _families(code, "")
    owner = {path: name for name, files in families.items() for path in files}
    free = {}
    for name, files in families.items():
        kept = {path for path in files if _is_free(code, path, name, owner)}
        whole = set().union(*(code.needs(path) for path in kept)) if kept else set()
        if code.size(kept) >= SMALLEST and code.size(whole - kept) <= MOST_BORROWED * code.size(kept) and code.size(whole) <= MOST * code.total:
            free[name] = kept
    placed = _join_loops(code, _place(code, free))
    groups = [_group(code, _own_folder(code, files) or name, files) for name, files in placed.items() if files]
    home = {path: group.name for group in groups for path in group.files}
    for group in groups:
        mine = set(group.files)
        group.needs = sorted({home[path] for item in mine for path in code.uses[item] if path not in mine})
        group.used_by = sum(1 for path, used in code.uses.items() if path not in mine and used & mine)
    return sorted((group for group in groups if group.used_by), key=lambda group: (-group.lines, group.name))


def _own_folder(code: Code, files: set[str]) -> str:
    """Return the folder that already holds these files and no others, or nothing."""
    folder = posixpath.commonpath([posixpath.dirname(path) for path in files])
    return folder if folder and files == {path for path in code.lines if path.startswith(f"{folder}/")} else ""


def language_code(source: SourceIndex | PackageScan) -> Code:
    """Return the code files of one language, tests left out, with what each one uses."""
    if isinstance(source, SourceIndex):
        lines = {path: code_lines(source.texts[path], tree) for path, tree in source.trees.items() if not is_test_path(path)}
        return Code(lines, {path: {ref.target for ref in references(source, path) if ref.target} for path in lines}, "python")
    lines = {path: item["lines"] for path, item in source.files.items() if not is_test_path(path)}
    return Code(lines, {path: {ref.target for ref in source.refs[path] if ref.target} for path in lines}, "javascript")


def all_groups(index: SourceIndex, scan: PackageScan) -> list[Group]:
    """Return the groups of both languages. What is in a package already is left out."""
    python = _language_groups(language_code(index), {path: references(index, path) for path in index.trees},
                              lambda path, ref: used_names(index, path, ref), STDLIB, index.package_of)
    return [*python, *_language_groups(language_code(scan), scan.refs, lambda _, ref: set(ref.names), scan.builtins, lambda _: "")]


def _language_groups(code: Code, refs: dict[str, list[Ref]], names_of: Callable[[str, Ref], set[str]], builtin: frozenset[str],
                     package_of: Callable[[str], str]) -> list[Group]:
    mine = {path: count for path, count in code.lines.items() if not package_of(path) and not (path.endswith("__init__.py") and count <= 1)}
    groups = find_groups(Code(mine, code.uses, code.language))
    for group in groups:
        inside = set(group.files)
        group.third_party = sorted({ref.external for path in inside for ref in refs[path] if ref.external and ref.external not in builtin})
        group.names = sorted({name for path in code.lines if path not in inside for ref in refs[path] if ref.target in inside
                              for name in names_of(path, ref)})
    return groups


def as_folders(groups: list[Group]) -> list[dict[str, object]]:
    """Write the moves the groups need in the shape `seams folders` moves files in, by the folder the files are in now."""
    by_folder: dict[str, dict[str, list[str]]] = {}
    for group in groups:
        for place, files in group.moves.items():
            for path in files:
                by_folder.setdefault(posixpath.dirname(path) or ".", {}).setdefault(place, []).append(path)
    ready = {group.folder for group in groups}
    return [{"folder": folder, "files": sum(map(len, places.values())), "stay": [],
             "groups": [{"folder": place, "purpose": "", "files": files, "package": place in ready} for place, files in sorted(places.items())]}
            for folder, places in sorted(by_folder.items())]


def _is_free(code: Code, path: str, family: str, owner: dict[str, str]) -> bool:
    outside = [item for item in code.needs(path) if owner.get(item) != family]
    return len(outside) <= BORROWED and sum(1 for item in outside if item in owner) <= FOREIGN


def _families(code: Code, folder: str) -> dict[str, set[str]]:
    """Return each folder that is a small enough part of the project, and the loose files of the others by first word."""
    children, loose = _inside(code, folder)
    found: dict[str, set[str]] = defaultdict(set)
    for path in loose if len(loose) >= LOOSE else ():
        if word := _first_word(path):
            found[posixpath.join(folder, word)].add(path)
    for child, files in children.items():
        place = posixpath.join(folder, child)
        if code.size(files) > MOST / 2 * code.total or (not folder and child in WRAPPERS):
            found.update(_families(code, place))
        else:
            found[posixpath.join(folder, _first_word(child) or child)] |= files
    return {name: files for name, files in found.items() if len(files) > 1}


def _inside(code: Code, folder: str) -> tuple[dict[str, set[str]], list[str]]:
    """Return the files below each child of a folder, and those directly in it."""
    children: dict[str, set[str]] = defaultdict(set)
    loose = []
    for path in code.lines:
        if not folder or path.startswith(f"{folder}/"):
            head, _, rest = path[len(folder) + 1 if folder else 0:].partition("/")
            children[head].add(path) if rest else loose.append(path)
    return children, loose


def _first_word(path: str) -> str:
    """Return the first word of a file's name, without the s that makes model and models two words."""
    stem = posixpath.basename(path).partition(".")[0]
    if stem in ("__init__", "__main__", "index"):
        return ""
    word = next((item for item in _WORDS.split(stem) if item), "").lower()
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _place(code: Code, free: dict[str, set[str]]) -> dict[str, set[str]]:
    """Give every file the groups need one home."""
    placed = {name: set(files) for name, files in free.items()}
    taken = {path for files in placed.values() for path in files}
    wanted: dict[str, set[str]] = defaultdict(set)
    for name, files in free.items():
        for path in set().union(*(code.needs(item) for item in files)) - taken:
            wanted[path].add(name)
    for path, names in wanted.items():
        if len(names) == 1:
            placed[next(iter(names))].add(path)
    shared = {path for path, names in wanted.items() if len(names) > 1}
    for piece in _joined(code, shared):
        users = sorted(set().union(*(wanted[path] for path in piece)), key=lambda name: code.size(placed[name]))
        if code.size(piece) >= SHARED_ALONE:
            first = Counter(_first_word(path) for path in piece).most_common(1)[0][0] or "shared"
            place = posixpath.join(posixpath.dirname(min(piece, key=lambda path: (path.count("/"), path))), first)
            placed[place if place not in placed else f"{place}_files"] = piece
        else:
            placed[users[0]] |= piece
    return placed


def _joined(code: Code, files: set[str]) -> list[set[str]]:
    """Split files into pieces that use each other or share the first word of their name."""
    near: dict[str, set[str]] = defaultdict(set)
    for path in files:
        for item in {*code.uses[path], *(other for other in files if _first_word(other) == _first_word(path))} & files:
            near[path].add(item)
            near[item].add(path)
    pieces, left = [], set(files)
    while left:
        piece, todo = set(), [min(left)]
        while todo:
            path = todo.pop()
            if path not in piece:
                piece.add(path)
                todo += near[path]
        pieces.append(piece)
        left -= piece
    return pieces


def _join_loops(code: Code, placed: dict[str, set[str]]) -> dict[str, set[str]]:
    """Join groups that need each other, since neither could be installed without the other."""
    while True:
        home = {path: name for name, files in placed.items() for path in files}
        needs = {name: {home[item] for path in files for item in code.uses[path] if item in home} - {name}
                 for name, files in placed.items()}
        loop = next(((one, other) for one in placed for other in _reach(needs, one) if one != other and one in _reach(needs, other)), None)
        if loop is None:
            return placed
        big, small = sorted(loop, key=lambda name: -code.size(placed[name]))
        placed = {name: files | placed[small] if name == big else files for name, files in placed.items() if name != small}


def _reach(needs: dict[str, set[str]], start: str) -> set[str]:
    seen: set[str] = set()
    todo = [start]
    while todo:
        for name in needs[todo.pop()] - seen:
            seen.add(name)
            todo.append(name)
    return seen


def _group(code: Code, name: str, files: set[str]) -> Group:
    """Say where the group would live and which files must move for that. In a folder it only partly fills, the few move."""
    parent, word = posixpath.split(name)
    start = len(parent) + 1 if parent else 0
    beside = {path[start:].split("/")[0] for path in files if path.startswith(f"{parent}/" if parent else "") and "/" in path[start:]}
    own = next((item for item in sorted(beside) if _first_word(item) == word), "")
    folder, join = posixpath.join(parent, own or word), "_" if code.language == "python" else "-"
    there = {path for path in code.lines if path.startswith(f"{folder}/")} if own else set()
    rest, moves = there - files, {}
    if rest and len(rest) > len(there & files):
        folder, rest = f"{folder}{join}parts", set()
    if rest:
        moves[f"{folder}{join}rest"] = sorted(rest)
    if coming := sorted(path for path in files if not path.startswith(f"{folder}/")):
        moves[folder] = coming
    return Group(posixpath.basename(folder), folder, sorted(files), code.size(files), code.language, moves)
