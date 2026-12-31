"""Move one plan module's JavaScript and TypeScript definitions with the Node helper, which rewrites their imports."""

from __future__ import annotations

from pathlib import Path

from codeseams.js_files.js_helper import run_helper
from codeseams.js_files.js_paths import alias_settings
from codeseams.moves.move_files import MoveError
from codeseams.moves.move_python import Move

TYPESCRIPT_SUFFIXES = (".ts", ".tsx", ".mts", ".cts")


def move_js(root: Path, files: list[str], plan_move: Move, checked: frozenset[str] = frozenset()) -> list[str]:
    """Carry out one module's moves in *root* and return the files it changed or made, sorted.

    *files* are the JS and TS files git tracks. The helper reads them all and edits only the moved code and the
    import lines that point at it, so every other byte stays. Bytes go both ways untouched, so CRLF files keep CRLF.
    *checked* lists files the developer trusts to load modules by names known only when they run.
    """
    if not plan_move.sources:
        return []
    texts = [{"path": path, "text": text} for path in files if (text := _text(root / path)) is not None]
    base, aliases = alias_settings(root)
    answer = run_helper("move", {
        "files": texts,
        "config": {"base": base, "aliases": aliases},
        "move": {"module": plan_move.module, "purpose": plan_move.purpose, "target": plan_move.target,
                 "sources": [[source, list(names)] for source, names in plan_move.sources]},
        "checked": sorted(checked),
    })
    if "problem" in answer:
        raise MoveError(str(answer["problem"]))
    changed = answer.get("files", {})
    for path, text in sorted(changed.items()):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(str(text).encode("utf-8"))
    return sorted(changed)


def _text(path: Path) -> str | None:
    """Return a file's text with its line endings as they are, or None when it is not UTF-8."""
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def js_suffix(paths: list[str]) -> str:
    """Return the file suffix for a module of JS or TS definitions from the files they come from.

    TypeScript wins over JavaScript, since TypeScript code cannot go into a JavaScript file, and a member from a
    `.tsx` or `.jsx` file makes it `.tsx` or `.jsx`, since JSX needs those. Otherwise the most common suffix wins.
    """
    suffixes = [Path(path).suffix for path in paths]
    typed = [suffix for suffix in suffixes if suffix in TYPESCRIPT_SUFFIXES]
    jsx = any(suffix in (".tsx", ".jsx") for suffix in suffixes)
    if typed:
        return ".tsx" if jsx else _most(typed)
    return ".jsx" if jsx else _most(suffixes)


def _most(suffixes: list[str]) -> str:
    """Return the most common suffix, the first in sort order on a tie."""
    counts: dict[str, int] = {}
    for suffix in suffixes:
        counts[suffix] = counts.get(suffix, 0) + 1
    return min(counts, key=lambda suffix: (-counts[suffix], suffix))
