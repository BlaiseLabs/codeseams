"""Compare PACKAGES.md with the workspace packages in the code and say which entries are stale or lack a use line."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from codeseams.package_map.package_map import Package, find_workspace_packages
from codeseams.package_map.package_map_file import FIELDS, MAP_FILE, read_map
from codeseams.package_map.package_text import USE_LIMIT
from codeseams.package_map.workspace_toml import requirement_name

_HEADING = re.compile(r"^##\s+(.+?)\s*$")
_ANY_FIELD = re.compile(r"^(" + "|".join(re.escape(label) for _, label in FIELDS) + r"):")
_USE = re.compile(r"^Use:[ \t]*(.*?)\s*$")


@dataclass(frozen=True)
class Reason:
    """One reason a package's entry fails, as a fixed code with an optional name and a plain sentence."""

    code: str
    name: str = ""

    def sentence(self) -> str:
        """Say the reason in plain words."""
        return _SENTENCES[self.code].format(name=self.name)


_SENTENCES = {
    "added": "It is a package in the code but has no entry in the map.",
    "removed": "It has an entry in the map but is no longer a package.",
    "renamed": "It was renamed from {name}, and the map still uses the old name.",
    "name added": "Public name {name} is in the code but not in the map.",
    "name removed": "Public name {name} is in the map but not in the code.",
    "dependency added": "Dependency {name} is declared but not in the map.",
    "dependency removed": "Dependency {name} is in the map but no longer declared.",
    "dependency changed": "Dependency {name} has a different version in the map.",
    "use missing": "It has no Use line.",
    "use empty": "Its Use line is empty.",
    "use multi-line": "Its Use line runs over more than one line.",
    "use too long": f"Its Use line is {{name}} characters, over the limit of {USE_LIMIT}.",
}


@dataclass
class MapCheck:
    """The result of checking PACKAGES.md. With no packages or a matching map it passes."""

    packages: int
    missing: bool = False
    unreadable: str = ""
    failures: dict[str, list[Reason]] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        """Return whether the map needs no change."""
        return not (self.missing or self.unreadable or self.failures)


def check_map(root: Path) -> MapCheck:
    """Check PACKAGES.md against the code with no model. A broken workspace config raises PackageMapError."""
    packages = find_workspace_packages(root)
    result = MapCheck(len(packages))
    if not packages:
        return result
    try:
        text = (root / MAP_FILE).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        result.missing = True
        return result
    except OSError as error:
        result.unreadable = str(error)
        return result
    for name, reasons in compare(packages, read_map(text), use_lines(text)).items():
        if reasons:
            result.failures[name] = reasons
    return result


def compare(packages: list[Package], entries: list[dict[str, object]],
            uses: dict[str, list[str]]) -> dict[str, list[Reason]]:
    """Return every reason per package name, in the order of the code's packages, then the map's leftovers."""
    mapped: dict[str, dict[str, object]] = {}
    for entry in entries:
        mapped.setdefault(str(entry["name"]), entry)
    known = {package.name for package in packages}
    unmatched = {name: entry for name, entry in mapped.items() if name not in known}
    found: dict[str, list[Reason]] = {}
    for package in packages:
        old = package.name if package.name in mapped else _renamed_from(package, unmatched)
        if old is None:
            found[package.name] = [Reason("added")]
            continue
        reasons = [Reason("renamed", old)] if old != package.name else []
        found[package.name] = reasons + _stale(package, mapped[old]) + use_problems(uses.get(old))
    found.update({name: [Reason("removed")] for name in unmatched})
    return found


def _renamed_from(package: Package, unmatched: dict[str, dict[str, object]]) -> str | None:
    """Return and claim the old name of a map entry in the same folder, which makes it a rename."""
    old = next((name for name, entry in unmatched.items() if entry.get("folder") == package.folder), None)
    if old is not None:
        del unmatched[old]
    return old


def _stale(package: Package, entry: dict[str, object]) -> list[Reason]:
    """Return the public names and dependencies that differ between the code and one map entry."""
    names = set(package.public_names)
    listed = {str(item) for item in entry.get("public_names", [])}
    reasons = [Reason("name added", name) for name in sorted(names - listed)]
    reasons += [Reason("name removed", name) for name in sorted(listed - names)]
    return reasons + _dependency_changes(package, [str(item) for item in entry.get("dependencies", [])])


def _dependency_changes(package: Package, listed: list[str]) -> list[Reason]:
    """Return the dependencies added, removed or given another version, matched by package name."""
    npm = package.kind == "npm"
    code = {dependency_name(item, npm): item for item in package.dependencies}
    mapped = {dependency_name(item, npm): item for item in listed}
    reasons = [Reason("dependency added", code[key]) for key in sorted(code.keys() - mapped.keys())]
    reasons += [Reason("dependency removed", mapped[key]) for key in sorted(mapped.keys() - code.keys())]
    return reasons + [Reason("dependency changed", key) for key in sorted(code.keys() & mapped.keys())
                      if code[key].replace(" ", "") != mapped[key].replace(" ", "")]


def dependency_name(dependency: str, npm: bool) -> str:
    """Return the package a dependency names. npm ones are written `name@range`, Python ones as requirements."""
    if npm:
        at = dependency.rfind("@")
        return dependency[:at] if at > 0 else dependency
    return requirement_name(dependency) or dependency.strip()


def use_lines(text: str) -> dict[str, list[str]]:
    """Return each entry's Use text as lines, from the `Use:` line to the next field, heading or blank line."""
    found: dict[str, list[str]] = {}
    current: list[str] | None = None
    name = ""
    for line in text.splitlines():
        heading = _HEADING.match(line)
        if heading:
            name, current = heading.group(1), None
            continue
        use = _USE.match(line)
        if use and name and name not in found:
            current = found[name] = [use.group(1)]
        elif current is not None and (not line.strip() or _ANY_FIELD.match(line)):
            current = None
        elif current is not None:
            current.append(line.strip())
    return found


def use_problems(lines: list[str] | None) -> list[Reason]:
    """Return what is wrong with one Use text. 120 characters after `Use:`, trimmed, still pass."""
    if lines is None:
        return [Reason("use missing")]
    if not any(lines) or lines == ["none"]:
        return [Reason("use empty")]
    if len(lines) > 1:
        return [Reason("use multi-line")]
    if len(lines[0]) > USE_LIMIT:
        return [Reason("use too long", str(len(lines[0])))]
    return []


def render_check(result: MapCheck) -> list[str]:
    """Write the result as plain terminal lines, one per failing package."""
    if not result.packages:
        return ["No workspace packages, so no package map is needed."]
    count = f"{result.packages} package{'s' if result.packages != 1 else ''}"
    if result.missing:
        return [(f"{MAP_FILE} is missing. This repository has {count}, so a newcomer has no map of what each one is "
                "for. Run seams packages --write-map to write it.")]
    if result.unreadable:
        return [f"{MAP_FILE} cannot be read ({result.unreadable})."]
    if result.passed:
        return [f"{MAP_FILE} matches the {count} in the code."]
    failing = len(result.failures)
    lines = [f"{MAP_FILE} does not match the code for {failing} package{'s' if failing != 1 else ''}."]
    lines += [f"  {name}. " + " ".join(reason.sentence() for reason in reasons)
              for name, reasons in result.failures.items()]
    lines.append("Run seams packages --write-map to update it from the code, then fix by hand any Use line named here.")
    return lines
