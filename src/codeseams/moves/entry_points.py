"""Find entry points published in pyproject.toml that name a definition a move would take away."""

from __future__ import annotations

from pathlib import Path

from codeseams.moves.move_files import Blocker
from codeseams.moves.move_guard import Moved
from codeseams.moves.move_paths import renamed

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - used only on Python 3.10
    import tomli as tomllib


def entry_point_blockers(root: Path, moved: list[Moved], move_published: bool = False) -> list[Blocker]:
    """Return one blocker for each published entry point whose module:object a move takes away.

    Installed scripts and plugins load these strings by path, so moving the object breaks them for everyone who
    installed the package. That change is the owner's call, so the mover stops instead.
    """
    if move_published:
        return []
    path = root / "pyproject.toml"
    try:
        text = path.read_text(encoding="utf-8")
        document = tomllib.loads(text)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return []
    found = []
    for value in published(document):
        module, _, rest = value.partition(":")
        name = rest.strip().split(" ")[0].split(".")[0]
        for item in moved:
            if module.strip() in item.source_names and name in item.names:
                line = _line_of(text, value)
                found.append(Blocker("pyproject.toml", line, f"pyproject.toml line {line} publishes {name} as the "
                                     f"entry point {value!r}, so moving it breaks every installed copy that loads "
                                     "it by that path.", f"Keep {name} in a module whose file is {item.source}. "
                                     "Pass --move-published-entry-points to rewrite the published path."))
    return found


def rewrite_published(root: Path, moved: list[Moved]) -> bool:
    """Rewrite published module paths for moved objects, preserving all other pyproject bytes."""
    path = root / "pyproject.toml"
    try:
        text = path.read_bytes().decode("utf-8")
        document = tomllib.loads(text)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return False
    replacements = _published_replacements(document, moved)
    changed = text
    for old, new in replacements.items():
        changed = changed.replace(f'"{old}"', f'"{new}"').replace(f"'{old}'", f"'{new}'")
    if changed == text:
        return False
    path.write_bytes(changed.encode("utf-8"))
    return True


def _published_replacements(document: dict, moved: list[Moved]) -> dict[str, str]:
    """Return exact entry point values and their new module paths."""
    replacements = {}
    for value in published(document):
        module, mark, rest = value.partition(":")
        name = rest.strip().split(" ")[0].split(".")[0]
        for item in moved:
            target = renamed(module.strip(), item.source, item.target)
            if mark and target and module.strip() in item.source_names and name in item.names:
                replacements[value] = f"{target}:{rest}"
    return replacements


def published(document: dict) -> list[str]:
    """Return every module:object string in the scripts and entry point tables of a pyproject document."""
    project = document.get("project", {})
    poetry = document.get("tool", {}).get("poetry", {})
    tables = [project.get("scripts"), project.get("gui-scripts"), poetry.get("scripts")]
    tables += _groups(project.get("entry-points")) + _groups(poetry.get("plugins"))
    values = []
    for table in tables:
        for value in (table.values() if isinstance(table, dict) else []):
            if isinstance(value, dict):
                value = value.get("reference") or value.get("callable")
            if isinstance(value, str) and ":" in value:
                values.append(value)
    return values


def _groups(table: object) -> list[object]:
    """Return the group tables of an entry point table such as [project.entry-points.group]."""
    return list(table.values()) if isinstance(table, dict) else []


def _line_of(text: str, value: str) -> int:
    """Return the first line holding the string, or 0 when it is spelled some other way."""
    for number, line in enumerate(text.splitlines(), 1):
        if value in line:
            return number
    return 0
