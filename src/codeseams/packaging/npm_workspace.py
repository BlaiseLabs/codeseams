"""Add an npm workspace member to the root package.json, keeping its key order, indent and line endings."""

from __future__ import annotations

import fnmatch
import json
import re

ROOT_RANGE_PREFIX = "^"
_INDENT = re.compile(r'^\{\s*?\r?\n([ \t]+)"')


class NpmWorkspaceError(Exception):
    """The root package.json cannot be changed safely, so apply changes nothing."""


def read_manifest(text: str) -> dict:
    """Parse a package.json, turning a parse error or a non-object into NpmWorkspaceError."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise NpmWorkspaceError(f"package.json does not parse ({error}).") from error
    if not isinstance(data, dict):
        raise NpmWorkspaceError("package.json is not a JSON object.")
    return data


def add_npm_member(text: str | None, folder: str, dist: str, version: str, root_name: str, bundled: bool = False) -> str:
    """Return package.json text that lists *folder* in `workspaces` and depends on *dist* at *version*.

    With no package.json a minimal private root is made. A `workspaces` pattern that already matches the folder is
    not added again. *bundled* makes npm pack the package inside the root one, so it needs no registry entry.
    The root depends on the package so a reader sees where its old imports now come from.
    """
    if text is None:
        data = {"name": root_name, "private": True, "workspaces": [folder],
                "dependencies": {dist: ROOT_RANGE_PREFIX + version}}
        if bundled:
            data["bundleDependencies"] = [dist]
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    data = read_manifest(text)
    _add_workspace(data, folder)
    _add_dependency(data, dist, ROOT_RANGE_PREFIX + version)
    if bundled:
        _bundle(data, dist, folder)
    return _dumped(data, text)


def _bundle(data: dict, dist: str, folder: str) -> None:
    """List *dist* among the packages npm packs inside this one, under whichever of npm's two names is there.

    The old paths lead into *folder*, so a package that lists the files it publishes has to list that too.
    """
    if isinstance(data.get("files"), list) and folder not in data["files"]:
        data["files"].append(folder)
    key = "bundledDependencies" if "bundledDependencies" in data else "bundleDependencies"
    listed = data.setdefault(key, [])
    if listed is True:
        return
    if not isinstance(listed, list):
        raise NpmWorkspaceError(f"package.json {key} is not a list.")
    if dist not in listed:
        listed.append(dist)


def _add_workspace(data: dict, folder: str) -> None:
    """List *folder* in `workspaces`, unless a pattern there matches it already."""
    workspaces = data.get("workspaces")
    if workspaces is None:
        data["workspaces"] = [folder]
        return
    if not isinstance(workspaces, list) or not all(isinstance(item, str) for item in workspaces):
        raise NpmWorkspaceError("package.json lists its workspaces as an object, the form yarn uses. Seams makes npm "
                                "workspaces, which list them as an array of folders.")
    patterns = [_plain(item) for item in workspaces]
    if any(item.startswith("!") and fnmatch.fnmatchcase(folder, item[1:]) for item in patterns):
        raise NpmWorkspaceError(f"package.json workspaces leave out {folder} with a `!` pattern.")
    if not any(not item.startswith("!") and fnmatch.fnmatchcase(folder, item) for item in patterns):
        workspaces.append(folder)


def _plain(pattern: str) -> str:
    """Drop a leading `./` and a trailing `/` from a workspaces pattern."""
    negated = pattern.startswith("!")
    body = pattern[1:] if negated else pattern
    body = body.removeprefix("./").rstrip("/")
    return f"!{body}" if negated else body


def _add_dependency(data: dict, dist: str, wanted: str) -> None:
    """Add *dist* to `dependencies`, unless the root already depends on it."""
    dependencies = data.setdefault("dependencies", {})
    if not isinstance(dependencies, dict):
        raise NpmWorkspaceError("package.json dependencies is not an object.")
    dependencies.setdefault(dist, wanted)


def _dumped(data: dict, original: str) -> str:
    """Write JSON with the original file's indent, line endings and final newline."""
    found = _INDENT.match(original)
    indent: str | int = found.group(1) if found else 2
    text = json.dumps(data, indent=indent, ensure_ascii=False)
    if original.endswith("\n"):
        text += "\n"
    return text.replace("\n", "\r\n") if "\r\n" in original else text
