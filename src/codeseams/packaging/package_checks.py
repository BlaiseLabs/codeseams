"""Checks and facts for making a package: where each public name lives, its dependencies and blocking settings."""

from __future__ import annotations

import ast
import configparser
import shlex
from importlib import metadata
from pathlib import Path

from codeseams.packaging.package_index import SourceIndex, is_test_path, references
from codeseams.packaging.packages import Unit, used_names
from codeseams.package_map.workspace_toml import WorkspaceError, normalize, read, requirement_name

_ERROR_CATEGORIES = frozenset({"", "Warning", "DeprecationWarning", "builtins.Warning", "builtins.DeprecationWarning"})


def bound_top_names(tree: ast.Module) -> set[str]:
    """Return every name a module binds at its top level, inside if, try and with blocks too, imports included."""
    names: set[str] = set()
    for node in _top_statements(tree.body):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((alias.asname or alias.name.split(".")[0]) for alias in node.names if alias.name != "*")
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(item.id for target in targets for item in ast.walk(target) if isinstance(item, ast.Name))
    return names


def _top_statements(body: list[ast.stmt]) -> list[ast.stmt]:
    """Return the statements that run at module level, opening if, try and with blocks."""
    found: list[ast.stmt] = []
    for node in body:
        found.append(node)
        if isinstance(node, (ast.If, ast.Try, ast.With)) or type(node).__name__ == "TryStar":
            for field in ("body", "orelse", "finalbody"):
                found.extend(_top_statements(getattr(node, field, [])))
            for handler in getattr(node, "handlers", []):
                found.extend(_top_statements(handler.body))
    return found


def homes(index: SourceIndex, unit: Unit, names: tuple[str, ...]) -> list[str]:
    """Return the import lines the package's __init__.py needs so it binds every public name.

    A file module binds them all already, or apply refuses. In a directory module a name that other code imports
    from a file inside it gets `from .file import name`.
    """
    head = f"{unit.name}/__init__.py" if unit.directory else unit.name
    missing = [name for name in names if name not in bound_top_names(index.trees[head])]
    if not missing:
        return []
    if not unit.directory:
        raise _refusal(f"Other code imports {', '.join(missing)} from {unit.name}, which does not define "
                       f"{'them' if len(missing) != 1 else 'it'}.")
    found = _name_files(index, unit)
    return sorted(_binding(index, unit, name, found.get(name, set())) for name in missing)


def _name_files(index: SourceIndex, unit: Unit) -> dict[str, set[str]]:
    """Map each public name to the module files outside code imports it from."""
    found: dict[str, set[str]] = {}
    for path in index.trees:
        if unit.holds(path) or is_test_path(path):
            continue
        for ref in references(index, path):
            if ref.target is not None and unit.holds(ref.target):
                for name in used_names(index, path, ref):
                    found.setdefault(name, set()).add(ref.target)
    return found


def _binding(index: SourceIndex, unit: Unit, name: str, files: set[str]) -> str:
    """Spell the one import that binds *name* in the package's __init__.py, or refuse when there is no single one."""
    options = set()
    for path in files:
        inner = path[len(unit.name) + 1:].removesuffix(".py").removesuffix("__init__").strip("/")
        if name in bound_top_names(index.trees[path]) or _is_child(index, path, name):
            options.add(f"from .{inner.replace('/', '.')} import {name}")
        elif inner.rpartition("/")[2] == name:
            options.add(f"from .{inner.rpartition('/')[0].replace('/', '.')} import {name}")
    if len(options) != 1:
        raise _refusal(f"Seams could not tell which file of {unit.name} gives {name}.")
    return options.pop()


def _is_child(index: SourceIndex, path: str, name: str) -> bool:
    """Say whether an __init__.py has a submodule called *name* next to it."""
    if not path.endswith("__init__.py"):
        return False
    folder = path.removesuffix("__init__.py")
    return f"{folder}{name}.py" in index.trees or f"{folder}{name}/__init__.py" in index.trees


def check_import_forms(index: SourceIndex, unit: Unit, old_names: set[str]) -> str | None:
    """Refuse imports inside the module that would break once it is a package.

    `import a.b.c` with no alias binds the old top name, which the package no longer has. A relative import that
    climbs out of the module stops working once the module moves.
    """
    for path in unit.files:
        tree = index.trees.get(path)
        problem = _import_problem(unit, path, tree, old_names) if tree is not None else None
        if problem:
            return problem
    return None


def _import_problem(unit: Unit, path: str, tree: ast.Module, old_names: set[str]) -> str | None:
    """Say what is wrong with the first breaking import in one file of the module, or return None."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            plain = next((alias.name for alias in node.names
                          if alias.asname is None and _under(alias.name, old_names)), None)
            if plain:
                return (f"{path} imports its own module as `import {plain}`. Change it to a from-import or give it "
                        "an alias, commit, and run seams apply again.")
        elif isinstance(node, ast.ImportFrom) and node.level and _climbs_out(unit, path, node.level):
            return (f"{path} has a relative import that climbs out of {unit.name}. Change it to an absolute import, "
                    "commit, and run seams apply again.")
    return None


def _under(name: str, old_names: set[str]) -> bool:
    """Say whether a dotted name is one of the module's old names or inside one."""
    return any(name == old or name.startswith(old + ".") for old in old_names)


def _climbs_out(unit: Unit, path: str, level: int) -> bool:
    """Say whether a relative import of *level* dots from *path* reaches above the module's own folder."""
    if not unit.directory:
        return True
    depth = path[len(unit.name) + 1:].count("/")
    return level - 1 > depth


def dependencies(data: dict, imports: list[str], module: str) -> list[str]:
    """Return a requirement for each third-party import, copied from the root project, or refuse.

    The root project's dependencies, optional dependencies and dependency groups are searched. No registry is asked.
    """
    declared = _declared(data)
    found, missing = [], []
    for name in imports:
        wanted = {normalize(name), *(normalize(dist) for dist in _distributions().get(name, []))}
        match = next((item for item in declared if requirement_name(item) in wanted), None)
        if match is None:
            missing.append(name)
        elif match not in found:
            found.append(match)
    if missing:
        raise _refusal(f"{module} imports {', '.join(missing)}, which the root pyproject.toml does not list, so "
                       "Seams cannot say which version the package needs. Add "
                       f"{'them' if len(missing) != 1 else 'it'} to [project] dependencies, commit, and run seams "
                       "apply again.")
    return sorted(found, key=requirement_name)


def _declared(data: dict) -> list[str]:
    """Return every requirement string the root project lists."""
    project = data.get("project", {})
    groups = [project.get("dependencies", []), *project.get("optional-dependencies", {}).values(),
              *data.get("dependency-groups", {}).values()]
    return [item for group in groups for item in group if isinstance(item, str)]


def _distributions() -> dict[str, list[str]]:
    """Map import names to the distributions that give them, from what is installed here."""
    try:
        return metadata.packages_distributions()
    except Exception:  # noqa: BLE001 - broken metadata only loses a hint
        return {}


def warnings_as_errors(root: Path, old_module: str) -> str | None:
    """Say where the repository's pytest settings turn DeprecationWarning into an error, or return None.

    The old path warns once the package exists, so such a setting would fail the repository's own tests.
    """
    for where, entries, options in _pytest_settings(root):
        if any(_is_error_filter(entry) for entry in entries) or _error_option(options):
            return (f"The pytest settings in {where} turn warnings into errors. After the move the old path "
                    f"{old_module} warns when it is imported, so your own tests would fail. Add "
                    f"\"ignore:{old_module} moved:DeprecationWarning\" to filterwarnings, commit, and run seams "
                    "apply again.")
    return None


def _is_error_filter(entry: str) -> bool:
    """Say whether one filterwarnings entry turns DeprecationWarning into an error."""
    parts = [part.strip() for part in entry.split(":")]
    return parts[0] == "error" and (len(parts) < 3 or parts[2] in _ERROR_CATEGORIES)


def _error_option(options: str) -> bool:
    """Say whether pytest's addopts holds -W error or -Werror."""
    try:
        words = shlex.split(options)
    except ValueError:
        words = options.split()
    for position, word in enumerate(words):
        value = word[2:] if word.startswith("-W") and len(word) > 2 else ""
        if word == "-W" and position + 1 < len(words):
            value = words[position + 1]
        if value and _is_error_filter(value):
            return True
    return False


def _pytest_settings(root: Path) -> list[tuple[str, list[str], str]]:
    """Return (file, filterwarnings entries, addopts) for each place pytest reads settings from."""
    found = []
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            tool = read(pyproject.read_text(encoding="utf-8")).get("tool", {})
        except (OSError, UnicodeDecodeError, WorkspaceError):
            tool = {}
        for table in (tool.get("pytest", {}).get("ini_options", {}), tool.get("pytest", {})):
            entries = table.get("filterwarnings", [])
            options = table.get("addopts", "")
            found.append(("pyproject.toml", [entries] if isinstance(entries, str) else list(entries),
                          " ".join(options) if isinstance(options, list) else str(options)))
    for name, section in (("pytest.ini", "pytest"), ("tox.ini", "pytest"), ("setup.cfg", "tool:pytest")):
        found.extend(_ini_settings(root / name, section))
    return found


def _ini_settings(path: Path, section: str) -> list[tuple[str, list[str], str]]:
    """Read filterwarnings and addopts from an ini-style pytest settings file."""
    if not path.is_file():
        return []
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(path, encoding="utf-8")
    except (configparser.Error, UnicodeDecodeError):
        return []
    if not parser.has_section(section):
        return []
    entries = [line.strip() for line in parser.get(section, "filterwarnings", fallback="").splitlines() if line.strip()]
    return [(path.name, entries, parser.get(section, "addopts", fallback=""))]


def _refusal(message: str) -> Exception:
    """Build the refusal for a package problem. Imported late, since apply imports nothing from here."""
    from codeseams.applying.apply import ApplyRefused

    return ApplyRefused(f"{message} Nothing was changed.", 1)
