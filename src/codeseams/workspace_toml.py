"""Add a uv workspace member to the root pyproject.toml as text, so comments and layout stay as they were."""

from __future__ import annotations

import fnmatch
import re
import sys

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10 only
    import tomli as tomllib

_HEADER = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$")


class WorkspaceError(Exception):
    """The root pyproject.toml cannot be changed safely, so apply changes nothing."""


def normalize(name: str) -> str:
    """Normalize a distribution name the way PEP 503 does."""
    return re.sub(r"[-_.]+", "-", name).lower()


def requirement_name(requirement: str) -> str:
    """Return the normalized distribution name a requirement string starts with, or an empty string."""
    found = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    return normalize(found.group(1)) if found else ""


def read(text: str) -> dict:
    """Parse TOML text, turning a parse error into WorkspaceError."""
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise WorkspaceError(f"pyproject.toml does not parse ({error}).") from error


def add_member(text: str | None, folder: str, dist: str) -> str:
    """Return pyproject text that lists *folder* as a uv workspace member and, in a project, depends on *dist*.

    With no pyproject.toml, or one with no [project] table, the root becomes a virtual workspace, which installs
    every member on uv sync. A project root gets *dist* in its dependencies with a workspace source, so uv sync
    installs it and the old import paths resolve.
    """
    if text is None:
        return f'[tool.uv.workspace]\nmembers = ["{folder}"]\n'
    data = read(text)
    if "project" in data:
        text = _add_dependency(text, data, dist)
        text = _add_source(text, read(text), dist)
    text = _add_to_workspace(text, read(text), folder)
    _check(read(text), folder, dist)
    return text


def _add_dependency(text: str, data: dict, dist: str) -> str:
    """Add *dist* to [project].dependencies, unless it is there already."""
    project = data["project"]
    if "dependencies" in project.get("dynamic", []):
        raise WorkspaceError("The root project declares its dependencies as dynamic, so Seams cannot add the new "
                             "package to them.")
    if any(requirement_name(item) == dist for item in project.get("dependencies", [])):
        return text
    if "dependencies" in project:
        return _append_to_array(text, "project", "dependencies", dist)
    return _insert_after_header(text, "project", f'dependencies = ["{dist}"]')


def _add_source(text: str, data: dict, dist: str) -> str:
    """Mark *dist* as a workspace source in [tool.uv.sources]."""
    sources = data.get("tool", {}).get("uv", {}).get("sources")
    line = f"{dist} = {{ workspace = true }}"
    if sources is None:
        return _append_table(text, "tool.uv.sources", line)
    if dist in sources:
        if sources[dist] != {"workspace": True}:
            raise WorkspaceError(f"[tool.uv.sources] already points {dist} somewhere else.")
        return text
    if _table_span(text, "tool.uv.sources") is None:
        raise WorkspaceError("[tool.uv.sources] is written inline, so Seams cannot add to it as text.")
    return _insert_after_header(text, "tool.uv.sources", line)


def _add_to_workspace(text: str, data: dict, folder: str) -> str:
    """List *folder* in [tool.uv.workspace].members, unless a member glob already matches it."""
    workspace = data.get("tool", {}).get("uv", {}).get("workspace")
    if workspace is None:
        return _append_table(text, "tool.uv.workspace", f'members = ["{folder}"]')
    if any(fnmatch.fnmatchcase(folder, pattern.rstrip("/")) for pattern in workspace.get("exclude", [])):
        raise WorkspaceError(f"[tool.uv.workspace] excludes {folder}, so it cannot become a member.")
    members = workspace.get("members")
    if members is not None and any(fnmatch.fnmatchcase(folder, item.rstrip("/")) for item in members):
        return text
    if _table_span(text, "tool.uv.workspace") is None:
        raise WorkspaceError("[tool.uv.workspace] is written inline, so Seams cannot add to it as text.")
    if members is None:
        return _insert_after_header(text, "tool.uv.workspace", f'members = ["{folder}"]')
    return _append_to_array(text, "tool.uv.workspace", "members", folder)


def _check(data: dict, folder: str, dist: str) -> None:
    """Make sure the edited text says what was meant, or refuse."""
    workspace = data.get("tool", {}).get("uv", {}).get("workspace", {})
    if not any(fnmatch.fnmatchcase(folder, item.rstrip("/")) for item in workspace.get("members", [])):
        raise WorkspaceError("Seams could not add the member to [tool.uv.workspace] safely.")
    if "project" not in data:
        return
    dependencies = data["project"].get("dependencies", [])
    sources = data.get("tool", {}).get("uv", {}).get("sources", {})
    if not any(requirement_name(item) == dist for item in dependencies) or dist not in sources:
        raise WorkspaceError("Seams could not add the new package to the root project's dependencies safely.")


def _table_span(text: str, table: str) -> tuple[int, int] | None:
    """Return the line numbers of a table's header and the line after its last line, or None."""
    lines = text.splitlines()
    start = None
    for number, line in enumerate(lines):
        found = _HEADER.match(line)
        if found is None:
            continue
        if start is not None:
            return start, number
        if _same_key(found.group(1), table) and not line.lstrip().startswith("[["):
            start = number
    return (start, len(lines)) if start is not None else None


def _same_key(written: str, table: str) -> bool:
    """Say whether a header such as [ tool . uv . "sources" ] names the table."""
    return [part.strip().strip('"').strip("'") for part in written.split(".")] == table.split(".")


def _insert_after_header(text: str, table: str, line: str) -> str:
    """Insert one line right after a table's header."""
    span = _table_span(text, table)
    if span is None:
        raise WorkspaceError(f"Seams could not find the [{table}] table as text.")
    lines = text.splitlines(keepends=True)
    lines.insert(span[0] + 1, line + "\n")
    return "".join(lines)


def _append_table(text: str, table: str, line: str) -> str:
    """Add a new table at the end of the file."""
    body = text if text.endswith("\n") or not text else text + "\n"
    gap = "\n" if body.strip() else ""
    return f"{body}{gap}[{table}]\n{line}\n"


def _append_to_array(text: str, table: str, key: str, value: str) -> str:
    """Add a string to an array written as `key = [ ... ]` inside a table, as its first item."""
    span = _table_span(text, table)
    if span is None:
        raise WorkspaceError(f"Seams could not find the [{table}] table as text.")
    lines = text.splitlines(keepends=True)
    offset = sum(len(line) for line in lines[:span[0] + 1])
    body = "".join(lines[span[0] + 1:span[1]])
    found = re.search(rf"(?m)^[ \t]*{re.escape(key)}[ \t]*=[ \t]*\[", body)
    if found is None:
        raise WorkspaceError(f"Seams could not find {key} in [{table}] as an array.")
    opening = offset + found.end() - 1
    closing = _closing_bracket(text, opening)
    inside = text[opening + 1:closing]
    item = _array_item(inside, value)
    return text[:opening + 1] + item + (inside.lstrip(" \t") if "\n" not in inside else inside) + text[closing:]


def _array_item(inside: str, value: str) -> str:
    """Spell *value* as a new first item, given the array's current contents. A trailing comma is valid TOML."""
    quoted = f'"{value}"'
    if "\n" in inside:
        indent = re.search(r"\n([ \t]+)\S", inside)
        return f"\n{indent.group(1) if indent else '    '}{quoted},"
    return f"{quoted}, " if inside.strip() else quoted


def _closing_bracket(text: str, opening: int) -> int:
    """Return the index of the bracket that closes the one at *opening*, skipping strings and comments."""
    depth, index = 0, opening
    while index < len(text):
        char = text[index]
        if char in "\"'":
            index = _string_end(text, index)
        elif char == "#":
            index = _line_end(text, index)
        elif char in "[]":
            depth += 1 if char == "[" else -1
            if depth == 0:
                return index
        index += 1
    raise WorkspaceError("An array in pyproject.toml is not closed.")


def _string_end(text: str, start: int) -> int:
    """Return the index of the quote that ends the string starting at *start*."""
    quote, index = text[start], start + 1
    while index < len(text) and text[index] != quote:
        index += 2 if quote == '"' and text[index] == "\\" else 1
    return index


def _line_end(text: str, start: int) -> int:
    """Return the index of the last character before the end of the line holding *start*."""
    end = text.find("\n", start)
    return (len(text) if end < 0 else end) - 1
