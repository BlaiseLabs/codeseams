"""Write PACKAGES.md from the code and read it back, keeping the hand-edited use and when-to-use lines."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from codeseams.package_map.package_map import Package, PackageMapError, find_workspace_packages

MAP_FILE = "PACKAGES.md"
KEPT = (("use", "Use"), ("when", "When to use"))
FIELDS = (*KEPT, ("workspace", "Workspace"), ("folder", "Folder"), ("entry", "Entry"),
          ("public_names", "Public names"), ("dependencies", "Dependencies"))
LISTS = ("public_names", "dependencies")
INTRO = ("What each package in this repository is for, so you know which one to open. Seams writes this file from "
         "the code with `seams packages --write-map` and each time `seams apply --package` makes a package. Edit the "
         "Use and When to use lines by hand and Seams keeps them. It rewrites the other lines from the code.")
_HEADING = re.compile(r"^##\s+(.+?)\s*$")
_FIELD = re.compile(r"^(" + "|".join(re.escape(label) for _, label in FIELDS) + r"):[ \t]*(.*?)\s*$")
_QUOTED = re.compile(r"`([^`]*)`")


@dataclass(frozen=True)
class MapWrite:
    """What writing the map did."""

    entries: list[dict[str, object]]
    written: bool
    changed: bool


def map_entries(root: Path) -> list[dict[str, object]]:
    """Return the map's entries, one per workspace package, as PACKAGES.md holds them and the report shows them.

    Public names, dependencies and paths come from the code. The use and when-to-use lines come from PACKAGES.md
    when it has them for the package, else from the package's description and public names. No model is called.
    """
    kept = {entry["name"]: entry for entry in read_map(_existing(root))}
    return [_entry(package, kept.get(package.name, {})) for package in find_workspace_packages(root)]


def write_map(root: Path) -> MapWrite:
    """Write or update PACKAGES.md. With no packages nothing is written and any old file is left alone."""
    entries = map_entries(root)
    if not entries:
        return MapWrite(entries, False, False)
    text = render_map(entries)
    path = root / MAP_FILE
    changed = _existing(root) != text
    if changed:
        path.write_text(text, encoding="utf-8")
    return MapWrite(entries, True, changed)


def _entry(package: Package, kept: dict[str, object]) -> dict[str, object]:
    """Build one entry, keeping the hand-written lines from the old map."""
    return {"name": package.name, "use": str(kept.get("use") or package.seed_use),
            "when": str(kept.get("when") or package.seed_when()), "workspace": "uv" if package.kind == "python" else "npm",
            "folder": package.folder, "entry": package.entry, "public_names": list(package.public_names),
            "dependencies": list(package.dependencies)}


def render_map(entries: list[dict[str, object]]) -> str:
    """Return the Markdown of PACKAGES.md for the entries."""
    lines = ["# Packages", "", INTRO]
    for entry in entries:
        lines += ["", f"## {entry['name']}", ""]
        lines += [f"{label}: {_written(entry, key)}" for key, label in FIELDS]
    return "\n".join(lines) + "\n"


def _written(entry: dict[str, object], key: str) -> str:
    """Spell one field's value. Lists are quoted with backticks, as requirement strings can hold commas."""
    value = entry.get(key)
    if key in LISTS:
        return ", ".join(f"`{item}`" for item in value) if value else "none"
    return str(value or "none")


def read_map(text: str) -> list[dict[str, object]]:
    """Parse PACKAGES.md into entries, in file order. Lines Seams does not know are ignored."""
    entries: list[dict[str, object]] = []
    for line in text.splitlines():
        heading = _HEADING.match(line)
        if heading:
            entries.append({"name": heading.group(1)})
            continue
        field = _FIELD.match(line)
        if field and entries:
            key = next(key for key, label in FIELDS if label == field.group(1))
            entries[-1].setdefault(key, _parsed(key, field.group(2)))
    return entries


def _parsed(key: str, value: str) -> object:
    """Read one field's value back."""
    if key in LISTS:
        return [] if value == "none" else _QUOTED.findall(value)
    if key == "entry" and value == "none":
        return ""
    return value


def _existing(root: Path) -> str:
    """Return the current PACKAGES.md, or an empty string when there is none. Bad bytes never lose the hand text."""
    try:
        return (root / MAP_FILE).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ""
    except OSError as error:
        raise PackageMapError(f"Seams could not read {MAP_FILE} ({error}).") from error
