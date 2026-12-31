"""Find the JavaScript and TypeScript modules that could stand alone as packages, through the Node helper."""

from __future__ import annotations

import posixpath
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from codeseams.js_files.js_helper import NodeMissing, run_helper
from codeseams.js_files.js_paths import SpecifierResolver
from codeseams.packaging.package_index import JS_INDEX_FILES, Ref
from codeseams.package_map.package_text import comment_use
from codeseams.packaging.packages import Facts, Unit, gather, select, units
from codeseams.source_files import (
    JS_SUFFIXES,
    _git_ignored,
    _is_virtual_environment,
    _matches_exclude,
    _walk,
    is_minified_name,
)
from codeseams.scoring.structure_js import readable_text

LANGUAGE = "javascript"


@dataclass
class PackageScan:
    """Candidates and merge suggestions, with the source texts and written use lines their cards need."""

    candidates: list[Facts] = field(default_factory=list)
    merges: list[Facts] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    texts: dict[str, str] = field(default_factory=dict)
    uses: dict[str, str | None] = field(default_factory=dict)
    refs: dict[str, list[Ref]] = field(default_factory=dict)
    files: dict[str, dict[str, Any]] = field(default_factory=dict)
    builtins: frozenset[str] = frozenset()
    groups: list[Any] = field(default_factory=list)


def find_js_packages(root: Path, settings: object, warn: Callable[[str], None]) -> PackageScan:
    """Return the JS and TS candidates. Node starts only when the repository holds JS or TS files.

    With no Node the JS and TS files are left out with one warning, so a Python project never needs Node.
    """
    texts = _texts(root, settings)
    if not texts:
        return PackageScan()
    try:
        answer = run_helper("packages", {"files": [{"path": path, "text": text} for path, text in texts.items()]})
    except NodeMissing as error:
        warn(f"Left out {len(texts)} JavaScript or TypeScript files. {error}")
        return PackageScan()
    files = {item["path"]: item for item in answer["files"] if "error" not in item}
    skipped = sorted(item["path"] for item in answer["files"] if "error" in item)
    resolver = SpecifierResolver(root, set(texts))
    references = _References(resolver, files, _builtins(answer.get("builtins", [])))
    refs = {path: references.of(path) for path in files}
    lines = {path: item["lines"] for path, item in files.items()}
    facts = gather(units(list(texts), skipped, LANGUAGE), refs, lines, lambda _path, ref: set(ref.names),
                   references.builtins)
    candidates, merges = select(facts, settings.get("package_min_lines", 50))
    uses = {item.unit.name: comment_use(files[head_file(item.unit)]["comments"]) for item in candidates}
    return PackageScan(candidates, merges, skipped, texts, uses, refs, files, references.builtins)


def _texts(root: Path, settings: object) -> dict[str, str]:
    """Read every included JS and TS file, tests too, leaving out declaration, minified and unreadable files."""
    candidates = [path for path in _walk(root, JS_SUFFIXES) if not _left_out(root, path, settings)]
    ignored = _git_ignored(root, candidates)
    result = {}
    for path in candidates:
        relative = path.relative_to(root).as_posix()
        if relative in ignored:
            continue
        text = readable_text(path)
        if text is not None:
            result[relative] = text
    return result


def _left_out(root: Path, path: Path, settings: object) -> bool:
    """Say whether a JS or TS file is not looked at: a declaration file, minified, excluded or in an environment."""
    relative = path.relative_to(root)
    if relative.name.endswith(".d.ts") or is_minified_name(relative.name) or _is_virtual_environment(root, path):
        return True
    return _matches_exclude(relative, settings.get("exclude"))


def _builtins(names: list[str]) -> frozenset[str]:
    """Return the Node built-in module names, without the `node:` prefix or a subpath."""
    return frozenset(_package_name(name.removeprefix("node:")) for name in names)


def _package_name(specifier: str) -> str:
    """Return the package a bare specifier names, such as `lodash` for `lodash/fp` or `@scope/name` for a subpath."""
    parts = specifier.split("/")
    return "/".join(parts[:2]) if specifier.startswith("@") and len(parts) > 1 else parts[0]


def head_file(unit: Unit) -> str:
    """Return the file whose leading comment describes the module. For a directory that is its index file."""
    if not unit.directory:
        return unit.name
    return next(path for path in unit.files if path.rpartition("/")[0] == unit.name
                and path.rpartition("/")[2] in JS_INDEX_FILES)


class _References:
    """Turn the helper's imports into references to repository files or to outside packages."""

    def __init__(self, resolver: SpecifierResolver, files: dict[str, dict[str, Any]], builtins: frozenset[str]) -> None:
        self.resolver = resolver
        self.files = files
        self.builtins = builtins

    def of(self, path: str) -> list[Ref]:
        """Return every import of one file as a reference."""
        return [self._ref(path, item) for item in self.files[path]["imports"]]

    def _ref(self, path: str, item: dict[str, Any]) -> Ref:
        """Resolve one import. A path that names no code file still points into the repository."""
        specifier = item["from"]
        target = self.resolver.resolve(path, specifier)
        if target is None:
            written = self._written(path, specifier)
            if written is not None:
                return Ref(written)
            if specifier.startswith("node:"):
                return Ref(None, external=_package_name(specifier[len("node:"):]))
            return Ref(None, external=_package_name(specifier))
        return Ref(target, names=tuple(sorted(self._names(target, item))))

    def _written(self, path: str, specifier: str) -> str | None:
        """Return the repository path a relative, absolute or aliased specifier names when no code file answers."""
        if specifier.startswith("."):
            return posixpath.normpath(posixpath.join(posixpath.dirname(path), specifier))
        if specifier.startswith("/"):
            return specifier
        return self.resolver.aliased_path(specifier)

    def _names(self, target: str, item: dict[str, Any]) -> set[str]:
        """Return the names an import takes. A whole-module import counts as one name, the module's own."""
        names = set(item["names"])
        if item["star"]:
            names |= self._exported(target, set())
        if item["whole"] or not names and not item["star"]:
            names.add(_stem(target))
        return names

    def _exported(self, path: str, seen: set[str]) -> set[str]:
        """Return the names `export * from` a file passes on: its exports but default, following its own stars."""
        if path in seen or path not in self.files:
            return set()
        seen.add(path)
        exports = self.files[path]["exports"]
        names = set(exports["names"]) - {"default"}
        for specifier in exports["stars"]:
            target = self.resolver.resolve(path, specifier)
            if target is not None:
                names |= self._exported(target, seen)
        return names


def _stem(path: str) -> str:
    """Name a module the way code calls it as a whole: the file name, or the folder of an index file."""
    folder, _, name = path.rpartition("/")
    if name in JS_INDEX_FILES:
        return folder.rpartition("/")[2] or name.partition(".")[0]
    return posixpath.splitext(name)[0]
