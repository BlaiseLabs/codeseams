"""Find the uv and npm workspace packages and read each one's use, public names and dependencies from its code."""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from pathlib import Path

from codeseams.package_map.package_homes import bundled_folders
from codeseams.package_map.package_map_js import js_entry, js_exports
from codeseams.package_map.package_text import NO_DESCRIPTION, shorten, written_use
from codeseams.package_map.workspace_toml import WorkspaceError, normalize, read, requirement_name

SHOWN_NAMES = 3


class PackageMapError(Exception):
    """A workspace config cannot be read, so the map cannot be made."""


@dataclass(frozen=True)
class Package:
    """One workspace package with the facts the map takes from its code."""

    name: str
    kind: str
    folder: str
    entry: str
    seed_use: str
    public_names: tuple[str, ...]
    dependencies: tuple[str, ...]

    def seed_when(self) -> str:
        """Return the first when-to-use line, made from the public names."""
        if not self.public_names:
            return "Reach for it when you need what its README describes."
        shown = [f"`{name}`" for name in self.public_names[:SHOWN_NAMES]]
        rest = len(self.public_names) - len(shown)
        if rest:
            listed = f"{', '.join(shown)} and {rest} more name{'s' if rest != 1 else ''}"
        else:
            listed = shown[0] if len(shown) == 1 else f"{', '.join(shown[:-1])} and {shown[-1]}"
        return shorten(f"Reach for it when your code needs {listed}.")


def find_workspace_packages(root: Path) -> list[Package]:
    """Return every member of the root's uv and npm workspace config, sorted by package name."""
    data = _toml(root / "pyproject.toml") if (root / "pyproject.toml").is_file() else {}
    found = [_python_package(root, folder) for folder in dict.fromkeys([*_uv_members(root), *bundled_folders(root, data)])]
    found += [_npm_package(root, folder) for folder in _npm_members(root)]
    return sorted(found, key=lambda item: (item.name, item.folder))


def _uv_members(root: Path) -> list[Path]:
    """Return the folders [tool.uv.workspace] lists, minus its excludes, that hold a pyproject.toml."""
    path = root / "pyproject.toml"
    if not path.is_file():
        return []
    workspace = _toml(path).get("tool", {}).get("uv", {}).get("workspace", {})
    excluded = _globbed(root, workspace.get("exclude", []))
    return [folder for folder in _globbed(root, workspace.get("members", []))
            if folder not in excluded and (folder / "pyproject.toml").is_file()]


def _npm_members(root: Path) -> list[Path]:
    """Return the folders package.json `workspaces` lists, minus `!` patterns, that hold a package.json."""
    path = root / "package.json"
    if not path.is_file():
        return []
    workspaces = _json(path).get("workspaces", [])
    if isinstance(workspaces, dict):
        workspaces = workspaces.get("packages", [])
    if not isinstance(workspaces, list):
        raise PackageMapError("package.json lists its workspaces in a form Seams does not read.")
    patterns = [str(item) for item in workspaces]
    excluded = _globbed(root, [item[1:] for item in patterns if item.startswith("!")])
    return [folder for folder in _globbed(root, [item for item in patterns if not item.startswith("!")])
            if folder not in excluded and (folder / "package.json").is_file()]


def _globbed(root: Path, patterns: list[str]) -> list[Path]:
    """Return the folders the workspace globs match, each once, in a stable order."""
    folders: dict[Path, None] = {}
    for pattern in patterns:
        cleaned = str(pattern).strip().rstrip("/").removeprefix("./")
        if not cleaned:
            continue
        for match in sorted(root.glob(cleaned)):
            if match.is_dir() and "node_modules" not in match.parts:
                folders[match] = None
    return list(folders)


def _python_package(root: Path, folder: Path) -> Package:
    """Read a uv member: its project table, its import package's __all__ and its declared dependencies."""
    project = _toml(folder / "pyproject.toml").get("project", {})
    name = normalize(str(project.get("name") or folder.name))
    head = _import_head(folder, name)
    tree, text = _parsed(head)
    use = str(project.get("description") or "").strip() or _readme_use(folder) or (
        written_use(text, tree) if tree else None) or NO_DESCRIPTION
    requirements = sorted((str(item) for item in project.get("dependencies", [])), key=requirement_name)
    return Package(name, "python", _relative(folder, root), _relative(head, root) if head else "", shorten(use),
                   tuple(sorted(python_names(tree))) if tree else (), tuple(requirements))


def _npm_package(root: Path, folder: Path) -> Package:
    """Read an npm member: its package.json and the names its entry file exports."""
    manifest = _json(folder / "package.json")
    entry = js_entry(folder, manifest)
    use = str(manifest.get("description") or "").strip() or _readme_use(folder) or NO_DESCRIPTION
    needs = manifest.get("dependencies") or {}
    dependencies = tuple(f"{key}@{needs[key]}" for key in sorted(needs)) if isinstance(needs, dict) else ()
    names = tuple(sorted(js_exports(entry))) if entry else ()
    return Package(str(manifest.get("name") or folder.name), "npm", _relative(folder, root),
                   _relative(entry, root) if entry else "", shorten(use), names, dependencies)


def _import_head(folder: Path, name: str) -> Path | None:
    """Return the package's import file, preferring the one named after the package."""
    wanted = name.replace("-", "_")
    for base in (folder / "src", folder):
        for path in (base / wanted / "__init__.py", base / f"{wanted}.py"):
            if path.is_file():
                return path
    others = sorted(folder.glob("src/*/__init__.py")) or sorted(folder.glob("src/*/*/__init__.py")) or sorted(
        path for path in folder.glob("*/__init__.py") if path.parent.name not in {"tests", "test"})
    return others[0] if others else None


def python_names(tree: ast.Module) -> set[str]:
    """Return the names in a literal __all__, else the public names the file binds at the top."""
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else []
        if any(isinstance(target, ast.Name) and target.id == "__all__" for target in targets):
            try:
                return {str(item) for item in ast.literal_eval(node.value)}
            except ValueError:
                break
    return {name for name in _bound(tree) if not name.startswith("_")}


def _bound(tree: ast.Module) -> set[str]:
    """Return the names a module binds at the top by def, class, assignment or relative import."""
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(target.id for target in targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.ImportFrom) and node.level:
            names.update(alias.asname or alias.name for alias in node.names if alias.name != "*")
    return names


def _readme_use(folder: Path) -> str | None:
    """Return the first paragraph line under the README's Purpose heading, if there is one."""
    path = folder / "README.md"
    if not path.is_file():
        return None
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for number, line in enumerate(lines):
        if line.strip().lower() == "## purpose":
            return next((item.strip() for item in lines[number + 1:] if item.strip()), None)
    return None


def _parsed(path: Path | None) -> tuple[ast.Module | None, str]:
    """Parse a Python file, or return no tree when it is missing or does not parse."""
    if path is None:
        return None, ""
    try:
        text = path.read_text(encoding="utf-8")
        return ast.parse(text), text
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
        return None, ""


def _toml(path: Path) -> dict:
    """Read a pyproject.toml, or raise PackageMapError."""
    try:
        return read(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, WorkspaceError) as error:
        raise PackageMapError(f"Seams could not read {path.name} in {path.parent.name} ({error}).") from error


def _json(path: Path) -> dict:
    """Read a package.json, or raise PackageMapError."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PackageMapError(f"Seams could not read {path.name} in {path.parent.name} ({error}).") from error
    if not isinstance(data, dict):
        raise PackageMapError(f"{path.name} in {path.parent.name} is not a JSON object.")
    return data


def _relative(path: Path, root: Path) -> str:
    """Return a path relative to the root, with forward slashes."""
    return path.relative_to(root).as_posix()
