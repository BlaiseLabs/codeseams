"""Read the files that are not code but may name code by its path, such as configs and scripts."""

from __future__ import annotations

import posixpath
from pathlib import Path

WORDS = (".md", ".mdx", ".txt", ".rst")
_SKIPPED = ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "uv.lock", "poetry.lock", "explain.json")
_LARGEST = 2_000_000


def read_other(root: Path, path: str) -> str:
    """Return the text of a file that could name another by its path, or nothing for documents, locks and data."""
    if path.endswith(WORDS) or posixpath.basename(path) in _SKIPPED or "/__snapshots__/" in path or path.startswith(".seams/"):
        return ""
    return read_text(root / path)


def read_text(path: Path) -> str:
    """Return a file's text, or nothing when it is very large or not text."""
    if path.stat().st_size > _LARGEST:
        return ""
    data = path.read_bytes()
    return "" if b"\0" in data[:8000] else data.decode("utf-8", "replace")
