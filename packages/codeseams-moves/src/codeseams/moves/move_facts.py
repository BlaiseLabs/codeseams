"""Read cheap facts about a Python file with Python's own parser, so the mover parses only files a move can touch."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from functools import lru_cache

from codeseams.moves.move_paths import resolve

_LOADER_WORDS = (b"import_module", b"__import__")


@dataclass(frozen=True)
class Facts:
    """What a file imports, whether it loads modules by name and the dotted strings it holds."""

    imports: frozenset[str]
    loads: bool
    strings: frozenset[str]


@lru_cache(maxsize=4096)
def file_facts(path: str, data: bytes) -> Facts | None:
    """Return the facts of one file's bytes, or None when Python's parser cannot read it.

    *imports* holds every dotted name an import statement anywhere in the file reaches, the module of a
    from-import and each module.name it may bind, spelled from the repository root for relative imports.
    """
    try:
        tree = ast.parse(data)
    except (SyntaxError, ValueError):
        return None
    imports: set[str] = set()
    strings: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = resolve(path, node.module, node.level)
            imports.add(base)
            imports.update(f"{base}.{alias.name}" if base else alias.name for alias in node.names)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and ("." in node.value or ":" in node.value):
            strings.add(node.value)
    return Facts(frozenset(imports), any(word in data for word in _LOADER_WORDS), frozenset(strings))
