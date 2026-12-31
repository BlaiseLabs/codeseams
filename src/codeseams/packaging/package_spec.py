"""Work out what making an agreed candidate a package will do, and refuse before anything changes."""

from __future__ import annotations

import keyword
import posixpath
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from codeseams.applying.apply import ApplyRefused
from codeseams.moves.move_paths import canonical_name, module_names
from codeseams.moves.move_python import Move
from codeseams.packaging.package_checks import (
    bound_top_names,
    check_import_forms,
    dependencies,
    homes,
    warnings_as_errors,
)
from codeseams.packaging.package_index import STDLIB, SourceIndex, is_test_path
from codeseams.package_map.package_text import NO_DESCRIPTION, written_use
from codeseams.packaging.packages import Facts, Unit, find_packages, module_tree
from codeseams.proving.proof_trees import defined_names
from codeseams.package_map.workspace_toml import WorkspaceError, add_member, normalize, read

PACKAGES_FOLDER = "packages"
START_VERSION = "0.1.0"
_DIST_NAME = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")


@dataclass(frozen=True)
class Spec:
    """Everything apply needs to make one package, worked out from the developer's checkout."""

    candidate: str
    directory: bool
    files: tuple[str, ...]
    dist: str
    import_name: str
    use: str
    names: tuple[str, ...]
    bindings: tuple[str, ...]
    old_names: tuple[str, ...]
    old_module: str
    dependencies: tuple[str, ...]
    requires_python: str | None
    lock: bool

    @property
    def folder(self) -> str:
        """Return the package folder, such as packages/shop-money."""
        return f"{PACKAGES_FOLDER}/{self.dist}"

    @property
    def source(self) -> str:
        """Return the folder that holds the package's code."""
        return f"{self.folder}/src/{self.import_name}"

    def new_path(self, old: str) -> str:
        """Return where one file of the module lives inside the package."""
        if not self.directory:
            return f"{self.source}/__init__.py"
        return f"{self.source}/{old[len(self.candidate) + 1:]}"

    def new_module(self, old: str) -> str:
        """Return the dotted name a moved file answers to inside the package."""
        rest = self.new_path(old)[len(self.source) + 1:].removesuffix(".py").removesuffix("__init__")
        return ".".join([self.import_name, *[part for part in rest.split("/") if part]])

    def shims(self) -> list[str]:
        """Return the old files that keep their path as a re-export. Test files move and leave nothing behind."""
        return [path for path in self.files if path.endswith(".py") and not is_test_path(path[len(self.candidate):])]


def package_spec(root: Path, settings: object, wanted: str) -> Spec:
    """Find the agreed candidate and work out its package, or raise ApplyRefused and change nothing."""
    index, candidates, _ = find_packages(root, settings)
    return python_spec(root, settings, index, chosen(candidates, wanted))


def python_spec(root: Path, settings: object, index: SourceIndex, facts: Facts) -> Spec:
    """Work out the uv workspace package for an agreed Python candidate, or raise ApplyRefused."""
    unit = facts.unit
    data = _root_data(root)
    dist, import_name = _names(root, data, index, unit)
    head = f"{unit.name}/__init__.py" if unit.directory else unit.name
    names = _interface(index, unit, facts)
    requirements = dependencies(data, sorted(facts.third_party), unit.name)
    _refuse_on(warnings_as_errors(root, canonical_name(root, head)))
    _refuse_on(_workspace_problem(root, dist))
    _refuse_on(check_import_forms(index, unit, module_names(root, head)))
    lock = (root / "uv.lock").is_file()
    if lock and shutil.which("uv") is None:
        raise ApplyRefused("The repository has a uv.lock, but uv is not installed, so Seams could not keep the lock "
                           "file up to date. Install uv, then run seams apply again. Nothing was changed.", 2)
    use = written_use(index.texts[head], module_tree(index, unit)) or NO_DESCRIPTION
    return Spec(unit.name, unit.directory, tuple(unit.files), dist, import_name, use, names,
                tuple(homes(index, unit, names)), tuple(sorted(module_names(root, head), key=len, reverse=True)),
                canonical_name(root, head), tuple(requirements), data.get("project", {}).get("requires-python"), lock)


def moves(root: Path, spec: Spec) -> list[Move]:
    """Describe the package as moves, so the proof compares every definition and checks every old import."""
    result = []
    for path in spec.shims():
        names = tuple(sorted(name for name in defined_names(root / path) if not _dunder(name)))
        result.append(Move(spec.import_name, spec.use, spec.new_path(path), ((path, names),) if names else ()))
    return result


def _dunder(name: str) -> bool:
    """Say whether a name describes its own file, as __all__ does, so the proof does not compare it."""
    return name.startswith("__") and name.endswith("__")


def _workspace_problem(root: Path, dist: str) -> str | None:
    """Try the root pyproject.toml edit on a copy of the text, so a file Seams cannot edit refuses up front."""
    path = root / "pyproject.toml"
    try:
        add_member(path.read_text(encoding="utf-8") if path.is_file() else None, f"{PACKAGES_FOLDER}/{dist}", dist)
    except (OSError, UnicodeDecodeError, WorkspaceError) as error:
        return f"{error}".rstrip(".") + "."
    return None


def _refuse_on(problem: str | None) -> None:
    """Refuse the apply with exit 1 when a check found a problem."""
    if problem:
        raise ApplyRefused(f"{problem} Nothing was changed.", 1)


def chosen(candidates: list[Facts], wanted: str) -> Facts:
    """Return the candidate the developer agreed, by its card name or the last part of it."""
    wanted = wanted.strip().rstrip("/")
    exact = [item for item in candidates if item.unit.name == wanted]
    short = [item for item in candidates if _stem(item.unit) in (wanted, posixpath.splitext(wanted)[0])]
    found = exact or short
    if len(found) == 1:
        return found[0]
    names = ", ".join(item.unit.name for item in candidates) or "none"
    if len(found) > 1:
        raise ApplyRefused(f"More than one candidate is called {wanted}. Give the full name, one of {names}. "
                           "Nothing was changed.", 1)
    raise ApplyRefused(f"{wanted} is not a package candidate, so there is nothing agreed to make. seams packages "
                       f"lists the candidates. Candidates now are {names}. Nothing was changed.", 1)


def _stem(unit: Unit) -> str:
    """Return a module's short name, such as money for src/shop/money.py or src/money.ts."""
    last = unit.name.rsplit("/", 1)[-1]
    return last if unit.directory else posixpath.splitext(last)[0]


def _root_data(root: Path) -> dict:
    """Read the root pyproject.toml, or return an empty table when there is none."""
    path = root / "pyproject.toml"
    if not path.is_file():
        return {}
    try:
        return read(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, WorkspaceError) as error:
        raise ApplyRefused(f"Seams could not read pyproject.toml ({error}). Nothing was changed.", 2) from error


def _names(root: Path, data: dict, index: SourceIndex, unit: Unit) -> tuple[str, str]:
    """Name the package after the project and the module, such as shop-money, and refuse on any clash."""
    project = normalize(str(data.get("project", {}).get("name") or root.name))
    own = normalize(_stem(unit))
    dist = own if own == project or own.startswith(project + "-") else f"{project}-{own}"
    import_name = dist.replace("-", "_")
    if not _DIST_NAME.match(dist) or not import_name.isidentifier() or keyword.iskeyword(import_name):
        raise ApplyRefused(f"The package name {dist} made from {unit.name} is not a valid name. Rename the module, "
                           "then run seams apply again. Nothing was changed.", 1)
    clash = _clash(root, data, index, dist, import_name)
    if clash:
        raise ApplyRefused(f"The new package would be called {dist}, but {clash}. Nothing was changed.", 1)
    return dist, import_name


def _clash(root: Path, data: dict, index: SourceIndex, dist: str, import_name: str) -> str:
    """Say why the name is taken, or return an empty string."""
    if dist == normalize(str(data.get("project", {}).get("name") or "")):
        return "the root project already has that name"
    if (root / PACKAGES_FOLDER / dist).exists():
        return f"{PACKAGES_FOLDER}/{dist} already exists"
    if any(name.split(".")[0] == import_name for name in index.dotted) or import_name in STDLIB:
        return f"the import name {import_name} is already taken"
    for path in sorted(root.glob("*/**/pyproject.toml")):
        if ".venv" in path.parts or "node_modules" in path.parts:
            continue
        try:
            name = read(path.read_text(encoding="utf-8")).get("project", {}).get("name")
        except (OSError, UnicodeDecodeError, WorkspaceError):
            continue
        if name and normalize(str(name)) == dist:
            return f"{path.parent.relative_to(root).as_posix()} already uses it"
    return ""


def _interface(index: SourceIndex, unit: Unit, facts: Facts) -> tuple[str, ...]:
    """Return the public names. Using the module itself as a whole adds no name, so it is left out."""
    head = index.trees[f"{unit.name}/__init__.py" if unit.directory else unit.name]
    names = {name for name in facts.names if name != _stem(unit) or name in bound_top_names(head)}
    if not names:
        raise ApplyRefused(f"Other code uses {unit.name} only as a whole module, so the package would export no "
                           "names. Nothing was changed.", 1)
    return tuple(sorted(names))
