"""Update documentation pages after methods become inherited."""
from __future__ import annotations

import re
from pathlib import Path


def fix_docs(repo: Path, plan: dict, old_bases: list[str]) -> list[str]:
    """Add inherited-members to autoclass pages which describe the split class."""
    dotted = plan["file"][:-3].replace("/", ".")
    for prefix in ("src.", "lib."):
        dotted = dotted.removeprefix(prefix)
    target = f"{dotted}.{plan['class']}"
    stop = old_bases[0] if old_bases else "object"
    edits: list[str] = []
    for page in _pages(repo):
        names = _autoclass_names(page, dotted, target, plan["class"])
        if names:
            edits.extend(_add_inherited_members(page, names, target, stop, page.relative_to(repo)))
    return edits


def _pages(repo: Path) -> list[Path]:
    """Return documentation files which are safe to edit."""
    pages = list(repo.rglob("*.rst")) + list(repo.rglob("*.md"))
    return sorted(
        page for page in pages
        if not any(part.startswith(".") or part in ("node_modules", "_build") for part in page.relative_to(repo).parts)
    )


def _autoclass_names(page: Path, dotted: str, target: str, cls_name: str) -> set[str]:
    """Return the matching autoclass names used by *page*."""
    text = page.read_text(errors="replace")
    root = dotted.split(".")[0]
    names = {target, f"{root}.{cls_name}"}
    pattern = rf"currentmodule(::|\}})\s*({re.escape(root)}|{re.escape(dotted)})\s*$"
    if re.search(pattern, text, re.MULTILINE):
        names.add(cls_name)
    return {name for name in names if f"autoclass:: {name}" in text}


def _add_inherited_members(page: Path, names: set[str], target: str, stop: str, label: Path) -> list[str]:
    """Write missing inherited-members options and describe the edits made."""
    lines = page.read_text(errors="replace").splitlines(keepends=True)
    out: list[str] = []
    edits: list[str] = []
    index = 0
    while index < len(lines):
        out.append(lines[index])
        if lines[index].strip() in {f".. autoclass:: {name}" for name in names}:
            options, index = _directive_options(lines, index + 1)
            if _needs_inherited_members(options):
                indent = options[0][:len(options[0]) - len(options[0].lstrip())]
                options.insert(1, f"{indent}:inherited-members: {stop}\n")
                edits.append(f"{label}: {target} gets ':inherited-members: {stop}'")
            out.extend(options)
            continue
        index += 1
    page.write_text("".join(out))
    return edits


def _directive_options(lines: list[str], index: int) -> tuple[list[str], int]:
    """Return the consecutive Sphinx options after a directive."""
    options: list[str] = []
    while index < len(lines) and lines[index].strip().startswith(":"):
        options.append(lines[index])
        index += 1
    return options, index


def _needs_inherited_members(options: list[str]) -> bool:
    """Say whether members are shown but inherited members are not."""
    return any(line.strip().startswith(":members:") for line in options) and not any(
        "inherited-members" in line for line in options
    )
