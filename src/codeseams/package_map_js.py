"""Read the names a JS or TS workspace package exports from its entry file, as plain text with no Node."""

from __future__ import annotations

import re
from pathlib import Path

_EXTENSIONS = (".ts", ".tsx", ".mts", ".js", ".mjs", ".cjs", ".jsx")
_ENTRY_KEYS = ("import", "default", "require", "types")
_DECLARED = re.compile(r"(?m)^\s*export\s+(?:declare\s+)?(?:async\s+)?(?:abstract\s+)?"
                       r"(?:function\s*\*?|class|const|let|var|enum|interface|type|namespace)\s+([A-Za-z_$][\w$]*)")
_DEFAULT = re.compile(r"(?m)^\s*export\s+default\b")
_LISTED = re.compile(r"(?m)^\s*export\s+(?:type\s+)?\{([^}]*)\}")
_STAR = re.compile(r"""(?m)^\s*export\s+\*\s+from\s+['"](\.[^'"]*)['"]""")
_STAR_AS = re.compile(r"""(?m)^\s*export\s+\*\s+as\s+([A-Za-z_$][\w$]*)\s+from""")
_COMMENTS = re.compile(r"/\*.*?\*/|//[^\n]*", re.DOTALL)
MAX_DEPTH = 5


def js_entry(folder: Path, manifest: dict) -> Path | None:
    """Return the package's entry file from `exports`, `module` or `main`, else its index file."""
    for written in (_exported_path(manifest.get("exports")), manifest.get("module"), manifest.get("main")):
        if isinstance(written, str) and written:
            found = _source_file(folder / written)
            if found:
                return found
    for base in ("index", "src/index"):
        found = _source_file(folder / base)
        if found:
            return found
    return None


def _exported_path(exports: object) -> object:
    """Return the path the `.` entry of an exports field points at."""
    if isinstance(exports, dict):
        exports = exports.get(".", exports)
    if isinstance(exports, dict):
        return next((exports[key] for key in _ENTRY_KEYS if isinstance(exports.get(key), str)), None)
    return exports


def _source_file(path: Path) -> Path | None:
    """Return the file a written path means, trying the source extensions when it has none or names a build file."""
    if path.is_file():
        return path
    stem = path.with_suffix("") if path.suffix in _EXTENSIONS else path
    tries = [stem.with_name(stem.name + extension) for extension in _EXTENSIONS]
    tries += [stem / f"index{extension}" for extension in _EXTENSIONS]
    return next((item for item in tries if item.is_file()), None)


def js_exports(path: Path, depth: int = 0) -> set[str]:
    """Return the named and default exports of a file, following relative `export * from` lines."""
    try:
        text = _COMMENTS.sub("", path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return set()
    names = set(_DECLARED.findall(text)) | set(_STAR_AS.findall(text))
    if _DEFAULT.search(text):
        names.add("default")
    for group in _LISTED.findall(text):
        names.update(_listed_name(item) for item in group.split(",") if item.strip())
    if depth < MAX_DEPTH:
        for written in _STAR.findall(text):
            found = _source_file(path.parent / written)
            if found:
                names |= js_exports(found, depth + 1) - {"default"}
    return names


def _listed_name(item: str) -> str:
    """Return the outside name of one `a as b` item in an export list."""
    words = item.replace("type ", " ").split()
    return words[-1] if words else ""
