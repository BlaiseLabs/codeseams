"""Find the modules that could stand alone as packages, and the ones too thin to be worth it."""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from codeseams.packaging.package_index import (
    ENTRY_FILES,
    NEVER_MODULES,
    STDLIB,
    Ref,
    SourceIndex,
    attribute_names,
    build_index,
    is_test_file,
    is_test_path,
    public_top_names,
    references,
)
from codeseams.package_map.package_text import code_lines

NAMES_PER_LINES = 10
WHOLE, WHOLE_FILES = 0.6, 20  # a folder with this much of the code in this many files is the project, not a part of it


@dataclass
class Unit:
    """One module. A file, or a directory with an __init__.py together with every file under it."""

    name: str
    directory: bool
    files: list[str] = field(default_factory=list)
    broken: bool = False
    language: str = "python"

    def holds(self, path: str) -> bool:
        """Say whether a repo-relative file belongs to this module."""
        return path.startswith(self.name + "/") if self.directory else path == self.name


@dataclass
class Facts:
    """What one module needs and how the rest of the code uses it."""

    unit: Unit
    clean: bool
    lines: int
    names: set[str]
    callers: Counter
    stdlib: set[str]
    third_party: set[str]
    tests: list[str]
    packages: set[str] = field(default_factory=set)  # packages inside the project that it needs


def find_packages(root: Path, settings: object) -> tuple[SourceIndex, list[Facts], list[Facts]]:
    """Return the index, the candidates and the merge suggestions, each sorted by lines from most to fewest."""
    index = build_index(root, settings)
    refs = {path: references(index, path) for path in index.trees}
    lines = {path: code_lines(index.texts[path], index.trees[path]) for path in index.trees}
    found = [unit for unit in units([*index.trees, *index.skipped], index.skipped) if not index.package_of(unit.name)]
    facts = gather(found, refs, lines, lambda path, ref: used_names(index, path, ref), STDLIB, index.package_of)
    candidates, merges = select(facts, settings.get("package_min_lines", 50))
    return index, candidates, merges


def select(facts: list[Facts], minimum: int) -> tuple[list[Facts], list[Facts]]:
    """Split the modules into candidates and merge suggestions, each sorted by lines from most to fewest.

    The folder that holds nearly all the code is the project itself. It would hide every part inside it, so it is left out.
    """
    total = sum(item.lines for item in facts if not item.unit.directory)
    usable = [item for item in facts if item.clean and item.names and item.lines >= minimum
              and not (item.unit.directory and len(item.unit.files) >= WHOLE_FILES and item.lines > WHOLE * total)]
    candidates = [item for item in usable if len(item.names) * NAMES_PER_LINES <= item.lines]
    merges = [item for item in usable if len(item.names) * NAMES_PER_LINES > item.lines]
    candidates = _outermost(candidates)
    merges = [item for item in merges if not any(_nested(item.unit, outer.unit) for outer in candidates)]
    return by_lines(candidates), by_lines(merges)


def units(files: list[str], skipped: list[str], language: str = "python") -> list[Unit]:
    """List every module. Test files and entry files such as __init__.py or index.ts are never modules on their own.

    A directory with an entry file is a module too, together with every file under it.
    """
    paths = sorted(files)
    result = [Unit(path, False, language=language) for path in paths
              if not is_test_path(path) and path.split("/")[-1] not in NEVER_MODULES]
    for path in paths:
        folder, _, name = path.rpartition("/")
        if folder and name in ENTRY_FILES and not is_test_path(path):
            result.append(Unit(folder, True, language=language))
    for unit in result:
        unit.files = [path for path in paths if unit.holds(path)]
        unit.broken = any(path in skipped for path in unit.files)
    return result


def gather(units_: list[Unit], refs: dict[str, list[Ref]], lines: dict[str, int],
           names_of: Callable[[str, Ref], set[str]], stdlib: frozenset[str],
           package_of: Callable[[str], str] = lambda _: "") -> list[Facts]:
    """Work out the facts of every module that holds no file that failed to parse.

    *package_of* names the package inside the project a file belongs to. Needing one of those is like needing an outside one.
    """
    return [_facts(refs, unit, lines, names_of, stdlib, package_of) for unit in units_ if not unit.broken]


def _facts(refs: dict[str, list[Ref]], unit: Unit, lines: dict[str, int], names_of: Callable[[str, Ref], set[str]],
           stdlib: frozenset[str], package_of: Callable[[str], str]) -> Facts:
    """Work out one module's imports, lines, outside callers and movable tests."""
    own = [path for path in unit.files if not is_test_path(path)]
    outward = [ref for path in own for ref in refs[path]]
    clean = all(ref.target is None and ref.external or ref.target is not None and (unit.holds(ref.target) or package_of(ref.target))
                for ref in outward)
    packages = {name for ref in outward if ref.target and not unit.holds(ref.target) and (name := package_of(ref.target))}
    externals = {ref.external for ref in outward if ref.external}
    names, callers = _callers(refs, unit, names_of)
    return Facts(unit, clean, sum(lines[path] for path in own), names, callers,
                 externals & stdlib, externals - stdlib, _movable_tests(refs, unit), packages)


def _callers(refs: dict[str, list[Ref]], unit: Unit, names_of: Callable[[str, Ref], set[str]]) -> tuple[set[str], Counter]:
    """Return the public names code outside the module imports, and how many of them each caller file uses."""
    names: set[str] = set()
    callers: Counter = Counter()
    for path, items in refs.items():
        if unit.holds(path) or is_test_path(path):
            continue
        used: set[str] = set()
        for ref in items:
            if ref.target is not None and unit.holds(ref.target):
                used |= names_of(path, ref)
        if used:
            names |= used
            callers[_module_of(path)] = len(used)
    return names, callers


def used_names(index: SourceIndex, path: str, ref: Ref) -> set[str]:
    """Return the names one import takes from the module. `import m` counts each m.name, or m itself when used whole."""
    if ref.names:
        if "*" in ref.names:
            return set(public_top_names(index.trees[ref.target]))
        return set(ref.names)
    found, whole = attribute_names(index.trees[path], ref.dotted)
    if whole or not found:
        found.add(Path(ref.target).stem if not ref.target.endswith("__init__.py") else Path(ref.target).parent.name)
    return found


def _module_of(path: str) -> str:
    """Name a caller file the way cards name modules. An entry file such as __init__.py stands for its directory."""
    folder, _, name = path.rpartition("/")
    return folder if folder and name in ENTRY_FILES else path


def _movable_tests(refs: dict[str, list[Ref]], unit: Unit) -> list[str]:
    """Return test files that import from the module and otherwise only from the standard library and outside."""
    result = []
    for path, items in refs.items():
        if not is_test_file(path):
            continue
        inside = [ref for ref in items if ref.target is not None and unit.holds(ref.target)]
        elsewhere = [ref for ref in items if ref.target is not None and not unit.holds(ref.target)]
        unresolved = [ref for ref in items if ref.target is None and not ref.external]
        if inside and not elsewhere and not unresolved:
            result.append(path)
    return result


def merge_target(facts: Facts) -> tuple[str, int]:
    """Return the caller that uses the most of the module's names, the first in path order on a tie."""
    return min(facts.callers.items(), key=lambda item: (-item[1], item[0]))


def _outermost(candidates: list[Facts]) -> list[Facts]:
    """Drop a candidate that sits inside another candidate directory, since the outer one already covers it."""
    return [item for item in candidates if not any(_nested(item.unit, other.unit) for other in candidates)]


def _nested(inner: Unit, outer: Unit) -> bool:
    """Say whether one module sits inside another directory module."""
    return outer.directory and inner.name != outer.name and inner.name.startswith(outer.name + "/")


def by_lines(items: list[Facts]) -> list[Facts]:
    """Sort modules by lines from most to fewest, then by name."""
    return sorted(items, key=lambda item: (-item.lines, item.unit.name))


def module_tree(index: SourceIndex, unit: Unit) -> ast.Module:
    """Return the file whose docstring describes the module. For a directory that is its __init__.py."""
    return index.trees[f"{unit.name}/__init__.py" if unit.directory else unit.name]
