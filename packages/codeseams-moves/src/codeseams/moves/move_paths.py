"""Name Python files as dotted modules and spell imports between them."""

from __future__ import annotations

from pathlib import Path


def path_parts(path: str) -> list[str]:
    """Return the dotted parts a repo-relative file path stands for, without .py or __init__."""
    parts = path.removesuffix(".py").split("/")
    if parts[-1] == "__init__":
        parts.pop()
    return parts


def canonical_name(root: Path, path: str) -> str:
    """Return the name other code would import a file by.

    Package folders (with __init__.py) are walked up. Above them, folders count as namespace packages up to the
    repository root or a top-level src folder, which is where Python looks first.
    """
    parts = path_parts(path)
    folders = path.split("/")[:-1]
    depth = _package_top(root, folders)
    inside = source_root(root, folders)
    if inside:
        return ".".join(parts[inside:])
    if depth < len(folders):
        return ".".join(parts[depth:])
    start = 1 if folders[:1] == ["src"] else 0
    return ".".join(parts[start:])


def source_root(root: Path, folders: list[str]) -> int:
    """Return how many leading folders lead to the src folder of a package inside the project, or 0 when there is none.

    A package may give one folder of a bigger import name, such as packages/shop-money/src/shop/money, and then no
    __init__.py says where the name starts.
    """
    for end in range(len(folders) - 1, 0, -1):
        if folders[end] == "src" and (root / "/".join(folders[:end]) / "pyproject.toml").is_file():
            return end + 1
    return 0


def _package_top(root: Path, folders: list[str]) -> int:
    """Return how many leading folders sit above the outermost package folder that holds the file."""
    depth = len(folders)
    while depth > 0 and (root / "/".join(folders[:depth]) / "__init__.py").is_file():
        depth -= 1
    return depth


def module_names(root: Path, path: str) -> set[str]:
    """Return every dotted name an import may use for a file: from the root, from src and from its packages."""
    parts = path_parts(path)
    folders = path.split("/")[:-1]
    names = {".".join(parts), canonical_name(root, path), ".".join(parts[_package_top(root, folders):])}
    if folders[:1] == ["src"]:
        names.add(".".join(parts[1:]))
    if inside := source_root(root, folders):
        names = {".".join(parts), ".".join(parts[inside:])}
    return {name for name in names if name}


def renamed(used: str, old_path: str, new_path: str) -> str | None:
    """Spell the new file's module the way *used* spelled the old one, or None when no common root fits."""
    old, new = path_parts(old_path), path_parts(new_path)
    used_parts = used.split(".")
    if len(used_parts) > len(old) or old[len(old) - len(used_parts):] != used_parts:
        return None
    root = old[:len(old) - len(used_parts)]
    if new[:len(root)] != root:
        return None
    return ".".join(new[len(root):])


def resolve(importer: str, module: str | None, level: int) -> str:
    """Turn an import's spelling into a dotted name. Relative ones are spelled from the repository root."""
    if not level:
        return module or ""
    folders = importer.split("/")[:-1]
    if level - 1 > len(folders):
        return ""
    package = folders[:len(folders) - level + 1]
    return ".".join(package + ([] if module is None else module.split(".")))


def relative_spelling(importer: str, dotted: str) -> tuple[int, str]:
    """Return the level and module for a relative import from *importer* of the root-spelled *dotted* name."""
    package = importer.split("/")[:-1]
    target = dotted.split(".") if dotted else []
    common = 0
    while common < min(len(package), len(target)) and package[common] == target[common]:
        common += 1
    return len(package) - common + 1, ".".join(target[common:])


def from_spelling(level: int, module: str) -> str:
    """Write the module part of a from-import, such as ..pkg.mod or a plain dotted name."""
    return "." * level + module
