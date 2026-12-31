"""Read JavaScript and TypeScript definitions, and the definitions each one uses, so a plan can group them."""

from __future__ import annotations

import hashlib
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from codeseams.js_files.js_helper import NodeMissing, run_helper
from codeseams.js_files.js_paths import SpecifierResolver
from codeseams.planning.plan import Definition, loaded_by_path
from codeseams.scoring.structure_js import readable_text

# Answers already read, keyed by project, path and text, so plan, check and layout start Node once a run.
_READ: dict[tuple[str, str, str], dict[str, Any]] = {}
_WARNED: set[str] = set()
_WHOLE_MODULE = ("*", "=")
_EXPORTS = ("exports.", "module.exports.")


def js_definitions(
    root: Path, paths: list[Path], skipped: dict[str, int] | None = None,
    warn: Callable[[str], None] | None = None,
) -> list[Definition]:
    """Return the top-level definitions of the JS and TS files, in path and source order.

    Declaration files (`.d.ts`), files tools load by path and minified files are left out. A file the parser
    rejects is left out and, when *skipped* is given, recorded there with the line of its first error. With no
    Node the files are left out with one warning a run. A helper that fails raises HelperError.
    """
    texts = _texts(root, paths)
    facts = _facts(root, texts, warn) if texts else {}
    files = {}
    for path, item in facts.items():
        if "error" in item:
            if skipped is not None:
                skipped[path] = item.get("line") or 0
        else:
            files[path] = item
    graph = _Graph(SpecifierResolver(root, files), files)
    return [definition for path in sorted(files) for definition in graph.definitions(path)]


def _texts(root: Path, paths: list[Path]) -> dict[str, str]:
    """Read the files a plan may move code out of, by relative path."""
    result = {}
    for path in paths:
        relative = path.relative_to(root).as_posix()
        if relative.endswith(".d.ts") or loaded_by_path(relative):
            continue
        text = readable_text(path)
        if text is not None:
            result[relative] = text
    return result


def _facts(root: Path, texts: dict[str, str], warn: Callable[[str], None] | None) -> dict[str, dict[str, Any]]:
    """Ask the helper about the files not read before, starting Node at most once."""
    keys = {path: (str(root), path, hashlib.sha256(text.encode()).hexdigest()) for path, text in texts.items()}
    unread = [{"path": path, "text": texts[path]} for path, key in keys.items() if key not in _READ]
    if unread:
        try:
            answer = run_helper("plan", {"files": unread})
        except NodeMissing as error:
            _warn_once(root, f"Left out {len(texts)} JavaScript or TypeScript files from the plan. {error}", warn)
            return {}
        for item in answer["files"]:
            _READ[keys[item["path"]]] = item
    return {path: _READ[key] for path, key in keys.items()}


def _warn_once(root: Path, message: str, warn: Callable[[str], None] | None) -> None:
    """Say once a run that Node is missing, on stderr unless the caller takes the message."""
    if str(root) in _WARNED:
        return
    _WARNED.add(str(root))
    if warn is not None:
        warn(message)
    else:
        print(message, file=sys.stderr)


def export_graph(resolver: SpecifierResolver, files: dict[str, dict[str, Any]]) -> _Graph:
    """Return the graph that follows each file's exported names through imports and re-exports to definitions."""
    return _Graph(resolver, files)


class _Graph:
    """Resolve the names each definition reads to the definitions behind them, across imports and re-exports."""

    def __init__(self, resolver: SpecifierResolver, files: dict[str, dict[str, Any]]) -> None:
        self.files = files
        self.ids = {path: _identifiers(path, item["definitions"]) for path, item in files.items()}
        self.local = {path: _by_name(path, item["definitions"], self.ids[path]) for path, item in files.items()}
        self.imports = {path: {entry["local"]: (entry["imported"], resolver.resolve(path, entry["from"]))
                               for entry in item["imports"]} for path, item in files.items()}
        self.exports = {path: [(entry, resolver.resolve(path, entry["from"]) if "from" in entry else None)
                               for entry in item["exports"]] for path, item in files.items()}

    def definitions(self, path: str) -> list[Definition]:
        """Return one file's definitions with their uses resolved."""
        result = []
        for item, identifier in zip(self.files[path]["definitions"], self.ids[path]):
            uses = set().union(*(self._use(path, use) for use in item["uses"])) - {identifier}
            lines = item["end"] - item["start"] + 1
            result.append(Definition(identifier, item["name"], path, lines, frozenset(uses)))
        return result

    def _use(self, path: str, use: str) -> set[str]:
        """Resolve one read name or dotted chain. An import wins over a definition of the same name."""
        head, _, rest = use.partition(".")
        imports = self.imports[path]
        if use in imports:
            imported, target = imports[use]
            name = "default" if imported == "=" else imported
            return set() if target is None or name == "*" else self.exported(target, name, set())
        if rest and head in imports and imports[head][0] in _WHOLE_MODULE and imports[head][1] is not None:
            return self.exported(imports[head][1], rest.partition(".")[0], set())
        for prefix in _EXPORTS:
            if use.startswith(prefix):
                return self.local[path].get(use[len(prefix):].partition(".")[0], set())
        return set(self.local[path].get(use, ()))

    def exported(self, path: str, name: str, seen: set[tuple[str, str]]) -> set[str]:
        """Return the definitions *path* exports as *name*, following re-exports and barrel files."""
        if (path, name) in seen:
            return set()
        seen.add((path, name))
        result = self._listed(path, name, seen)
        if result or name in self.local[path]:
            return result or set(self.local[path][name])
        if name == "default":
            return result
        for entry, target in self.exports[path]:
            if entry["name"] == "*" and target is not None:
                result |= self.exported(target, name, seen)
        return result

    def _listed(self, path: str, name: str, seen: set[tuple[str, str]]) -> set[str]:
        """Return what the file's export lists, such as `export {a as name}`, say *name* stands for."""
        result: set[str] = set()
        for entry, target in self.exports[path]:
            if entry["name"] != name:
                continue
            if "local" in entry:
                result |= self._local_name(path, entry["local"], seen)
            elif target is not None and entry["imported"] not in _WHOLE_MODULE:
                result |= self.exported(target, entry["imported"], seen)
        return result

    def _local_name(self, path: str, name: str, seen: set[tuple[str, str]]) -> set[str]:
        """Return what a name exported from this file stands for, a definition here or one it imported."""
        imported, target = self.imports[path].get(name, (None, None))
        if imported is None:
            return set(self.local[path].get(name, ()))
        if target is None or imported in _WHOLE_MODULE:
            return set()
        return self.exported(target, imported, seen)


def _identifiers(path: str, definitions: list[dict[str, Any]]) -> list[str]:
    """Name each definition `path::name`, adding `@line` when the file defines the name more than once."""
    totals: dict[str, int] = {}
    for item in definitions:
        totals[item["name"]] = totals.get(item["name"], 0) + 1
    return [f"{path}::{item['name']}" + (f"@{item['start']}" if totals[item["name"]] > 1 else "")
            for item in definitions]


def _by_name(path: str, definitions: list[dict[str, Any]], identifiers: list[str]) -> dict[str, set[str]]:
    """Map each name to the definitions in this file that bind it."""
    result: dict[str, set[str]] = {}
    for item, identifier in zip(definitions, identifiers):
        result.setdefault(item["name"], set()).add(identifier)
    return result
