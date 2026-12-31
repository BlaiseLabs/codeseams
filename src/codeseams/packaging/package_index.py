"""Read every Python file once and resolve its imports to repository files or outside dependencies."""

from __future__ import annotations

import ast
import sys
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from codeseams.moves.move_paths import module_names, resolve
from codeseams.package_map.package_homes import package_homes
from codeseams.package_map.package_text import code_lines
from codeseams.source_files import _SKIPPED_DIRECTORIES, _git_ignored, _is_virtual_environment, _matches_exclude

JS_INDEX_FILES = frozenset(f"index{suffix}" for suffix in (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"))
ENTRY_FILES = frozenset({"__init__.py"}) | JS_INDEX_FILES
NEVER_MODULES = frozenset({"__init__.py", "__main__.py", "conftest.py"}) | JS_INDEX_FILES
_JS_SUFFIXES = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx")
STDLIB = frozenset(sys.stdlib_module_names) - {"__future__"}


@dataclass(frozen=True)
class Ref:
    """One imported thing. Target is a repository file, or None for a dependency or an unresolved relative import."""

    target: str | None
    names: tuple[str, ...] = ()
    alias: str | None = None
    dotted: str = ""
    external: str | None = None


@dataclass
class SourceIndex:
    """All parsed Python files, the dotted names that reach them, and the files that failed to parse."""

    trees: dict[str, ast.Module] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)
    dotted: dict[str, str] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)
    homes: dict[str, str] = field(default_factory=dict)
    _kept: dict[tuple[str, str], Any] = field(default_factory=dict, repr=False, compare=False)

    def once(self, kind: str, path: str, work: Callable[[], Any]) -> Any:
        """Do a piece of reading once for a file and give the same answer after that."""
        key = (kind, path)
        if key not in self._kept:
            self._kept[key] = work()
        return self._kept[key]

    def package_of(self, path: str) -> str:
        """Return the package inside the project that a file belongs to, or an empty string."""
        return next((name for folder, name in self.homes.items() if path.startswith(f"{folder}/")), "")


def is_test_path(path: str) -> bool:
    """Say whether a repo-relative path is test code.

    That is test_*.py, *_test.py, conftest.py or any file under tests/, and for JS or TS also *.test.*, *.spec.*
    and any file under __tests__/ or __mocks__/.
    """
    parts = path.split("/")
    name = parts[-1]
    if name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py":
        return True
    if any(part in {"test", "tests"} for part in parts[:-1]):
        return True
    return name.endswith(_JS_SUFFIXES) and (".test." in name or ".spec." in name
                                            or any(part in {"__tests__", "__mocks__"} for part in parts[:-1]))


def is_test_file(path: str) -> bool:
    """Say whether a path is a test file that can move with a package. Shared helpers such as conftest.py are not."""
    return is_test_path(path) and path.split("/")[-1] not in {"conftest.py", "__init__.py"}


def build_index(root: Path, settings: object) -> SourceIndex:
    """Parse every included Python file under the root. A file that fails to parse is listed in skipped."""
    index = SourceIndex(homes=package_homes(root))
    for path in _python_paths(root, settings):
        relative = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)  # an odd escape in their code is not news here
                index.trees[relative] = ast.parse(text, filename=relative)
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            index.skipped.append(relative)
            continue
        index.texts[relative] = text
    for relative in index.trees:
        for name in sorted(module_names(root, relative)):
            index.dotted.setdefault(name, relative)
    return index


def _python_paths(root: Path, settings: object) -> list[Path]:
    """Return the Python files Seams looks at, tests included, in path order."""
    ignored = _git_ignored(root)
    excludes = settings.get("exclude")
    result = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        if any(part in _SKIPPED_DIRECTORIES or part.startswith(".") for part in relative.parts[:-1]):
            continue
        if relative.as_posix() in ignored or _matches_exclude(relative, excludes) or _is_virtual_environment(root, path):
            continue
        result.append(path)
    return result


def references(index: SourceIndex, path: str) -> list[Ref]:
    """Return every import in a file, at any depth, including function-level and TYPE_CHECKING imports."""
    return index.once("references", path, lambda: _references(index, path))


def lines_of(index: SourceIndex, path: str) -> int:
    """Return how many lines of a file hold code."""
    return index.once("lines", path, lambda: code_lines(index.texts[path], index.trees[path]))


def _references(index: SourceIndex, path: str) -> list[Ref]:
    refs: list[Ref] = []
    for node in ast.walk(index.trees[path]):
        if isinstance(node, ast.Import):
            refs.extend(_plain_import(index, alias) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            refs.extend(_from_import(index, path, node))
    return refs


def _plain_import(index: SourceIndex, alias: ast.alias) -> Ref:
    """Resolve `import a.b.c` to the longest dotted name a repository file answers to."""
    parts = alias.name.split(".")
    for end in range(len(parts), 0, -1):
        target = index.dotted.get(".".join(parts[:end]))
        if target is not None:
            bound = alias.asname or parts[0]
            prefix = alias.asname or ".".join(parts[:end])
            return Ref(target, alias=bound, dotted=prefix)
    return Ref(None, external=parts[0])


def _from_import(index: SourceIndex, path: str, node: ast.ImportFrom) -> list[Ref]:
    """Resolve `from m import x`. A name that is itself a repository file binds that file like `import m.x as x`."""
    base = resolve(path, node.module, node.level)
    if not node.level and base == "__future__":
        return []
    base_target = index.dotted.get(base) if base else None
    refs = []
    for alias in node.names:
        bound = alias.asname or alias.name
        sub = index.dotted.get(f"{base}.{alias.name}") if base and alias.name != "*" else None
        if sub is not None:
            refs.append(Ref(sub, alias=bound, dotted=bound))
        elif base_target is not None:
            refs.append(Ref(base_target, names=(alias.name,)))
        elif node.level:
            refs.append(Ref(None, names=(alias.name,)))
        else:
            refs.append(Ref(None, external=base.split(".")[0]))
    return refs


def attribute_names(index: SourceIndex, path: str, prefix: str) -> tuple[set[str], bool]:
    """Return the names a file uses as `prefix.name`, and whether it also uses the prefix as a whole."""
    chains, plain = index.once("chains", path, lambda: _chains(index.trees[path]))
    names: set[str] = set()
    inside: set[int] = set()
    for spelled, ids in chains:
        if spelled.startswith(f"{prefix}."):
            names.add(spelled[len(prefix) + 1:].split(".")[0])
            inside.update(ids)
    return names, "." not in prefix and bool(plain.get(prefix, set()) - inside)


def _chains(tree: ast.Module) -> tuple[list[tuple[str, list[int]]], dict[str, set[int]]]:
    """Return every attribute chain in a file, and the nodes of each plain name."""
    chains, plain = [], {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and (chain := _chain(node)) is not None:
            chains.append(chain)
        elif isinstance(node, ast.Name):
            plain.setdefault(node.id, set()).add(id(node))
    return chains, plain


def _chain(node: ast.Attribute) -> tuple[str, list[int]] | None:
    """Spell an attribute chain such as a.b.c, with the ids of the nodes it is made of, or None."""
    parts, ids = [node.attr], [id(node)]
    value = node.value
    while isinstance(value, ast.Attribute):
        parts.append(value.attr)
        ids.append(id(value))
        value = value.value
    if not isinstance(value, ast.Name):
        return None
    ids.append(id(value))
    return ".".join([value.id, *reversed(parts)]), ids


def public_top_names(tree: ast.Module) -> list[str]:
    """Return the names `from m import *` binds. Use __all__ when it is a literal list, else names without _."""
    for node in tree.body:
        if (isinstance(node, ast.Assign) and isinstance(node.value, (ast.List, ast.Tuple))
                and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets)):
            return [item.value for item in node.value.elts if isinstance(item, ast.Constant)]
    names = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(node.name)
        elif isinstance(node, ast.Assign):
            names.extend(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.append(node.target.id)
    return [name for name in names if not name.startswith("_")]
