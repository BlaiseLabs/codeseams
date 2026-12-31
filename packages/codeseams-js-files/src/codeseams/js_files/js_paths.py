"""Turn a JS or TS import specifier into a project file, following relative paths and tsconfig or jsconfig aliases."""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Collection
from pathlib import Path

_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
# TypeScript lets `./user.js` name `user.ts`, as ES modules need the extension the built file will have.
_SWAPS = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}
_JSONC_NOISE = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', re.DOTALL)
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")
_CONFIG_FILES = ("tsconfig.json", "jsconfig.json")


class SpecifierResolver:
    """Find the file an import names among the files a plan reads."""

    def __init__(self, root: Path, files: Collection[str]) -> None:
        self.files = files
        self.base, self.aliases = alias_settings(root)

    def resolve(self, importer: str, specifier: str) -> str | None:
        """Return the project file *specifier* names when imported from *importer*, or None for a package."""
        if specifier.startswith("."):
            folder = posixpath.dirname(importer)
            return self._file(posixpath.normpath(posixpath.join(folder, specifier)))
        for written in self._aliased(specifier):
            found = self._file(written)
            if found:
                return found
        return None

    def aliased_path(self, specifier: str) -> str | None:
        """Return the first path a tsconfig `paths` alias turns a specifier into, or None when no alias matches."""
        for pattern, targets in self.aliases:
            star = _star_match(pattern, specifier)
            if star is not None and targets:
                return _join(self.base or ".", targets[0].replace("*", star, 1))
        return None

    def _aliased(self, specifier: str) -> list[str]:
        """Return the paths a tsconfig alias or baseUrl turns a bare specifier into."""
        result = []
        for pattern, targets in self.aliases:
            star = _star_match(pattern, specifier)
            if star is not None:
                result.extend(_join(self.base or ".", target.replace("*", star, 1)) for target in targets)
        if self.base is not None:
            result.append(_join(self.base, specifier))
        return result

    def _file(self, base: str) -> str | None:
        """Return the scanned file a path names, with or without its extension, or as a folder with an index file."""
        stem, suffix = posixpath.splitext(base)
        candidates = [base, *(base + extension for extension in _EXTENSIONS)]
        candidates.extend(stem + swap for swap in _SWAPS.get(suffix, ()))
        candidates.extend(f"{base}/index{extension}" for extension in _EXTENSIONS)
        return next((candidate for candidate in candidates if candidate in self.files), None)


def _star_match(pattern: str, specifier: str) -> str | None:
    """Return what the `*` in an alias pattern stands for in *specifier*, or None when it does not match."""
    if "*" not in pattern:
        return "" if pattern == specifier else None
    before, _, after = pattern.partition("*")
    fits = specifier.startswith(before) and specifier.endswith(after) and len(specifier) >= len(before + after)
    return specifier[len(before):len(specifier) - len(after)] if fits else None


def _join(base: str, path: str) -> str:
    """Join a path to the alias base folder, relative to the project root."""
    return posixpath.normpath(posixpath.join(base, path))


def alias_settings(root: Path) -> tuple[str | None, list[tuple[str, list[str]]]]:
    """Read baseUrl and paths from the root tsconfig.json or jsconfig.json. A file that cannot be read gives none."""
    for name in _CONFIG_FILES:
        options = _compiler_options(root / name)
        if options is None:
            continue
        base = options.get("baseUrl")
        base = posixpath.normpath(base) if isinstance(base, str) else None
        paths = options.get("paths") if isinstance(options.get("paths"), dict) else {}
        aliases = [(key, [item for item in value if isinstance(item, str)])
                   for key, value in sorted(paths.items(), key=lambda pair: -len(pair[0]))
                   if isinstance(value, list)]
        return base, aliases
    return None, []


def _compiler_options(path: Path) -> dict | None:
    """Return compilerOptions from a JSON file that may hold comments and trailing commas."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    cleaned = _TRAILING_COMMA.sub(r"\1", _JSONC_NOISE.sub(lambda match: match.group(1) or "", text))
    try:
        document = json.loads(cleaned)
    except json.JSONDecodeError:
        return None
    options = document.get("compilerOptions") if isinstance(document, dict) else None
    return options if isinstance(options, dict) else {}
