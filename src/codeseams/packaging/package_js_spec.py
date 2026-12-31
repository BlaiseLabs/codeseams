"""Work out what making an agreed JavaScript or TypeScript candidate an npm workspace package will do."""

from __future__ import annotations

import json
import os
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from codeseams.applying.apply import ApplyRefused
from codeseams.js_files.js_helper import run_helper
from codeseams.js_files.js_paths import SpecifierResolver, alias_settings
from codeseams.moves.move_python import Move
from codeseams.packaging.npm_workspace import NpmWorkspaceError, add_npm_member, read_manifest
from codeseams.packaging.package_index import is_test_path
from codeseams.packaging.package_js import PackageScan, head_file
from codeseams.packaging.package_spec import PACKAGES_FOLDER, START_VERSION
from codeseams.package_map.package_text import NO_DESCRIPTION
from codeseams.packaging.packages import Facts, Unit

_NPM_NAME = re.compile(r"^(?:@[a-z0-9~-][a-z0-9._~-]*/)?[a-z0-9~-][a-z0-9._~-]*$")
_NPM_NAME_LIMIT = 214
TYPESCRIPT_SUFFIXES = (".ts", ".tsx", ".mts", ".cts")
_SWAPS = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}
_SECTIONS = ("dependencies", "optionalDependencies", "peerDependencies", "devDependencies")
_OTHER_MANAGERS = (("pnpm-workspace.yaml", "pnpm"), ("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"))
_COPIED_KEYS = ("type", "engines")


@dataclass(frozen=True)
class JsSpec:
    """Everything apply needs to make one npm workspace package, worked out from the developer's checkout."""

    candidate: str
    directory: bool
    files: tuple[str, ...]
    dist: str
    folder: str
    use: str
    names: tuple[str, ...]
    types: frozenset[str]
    homes: tuple[tuple[str, tuple[str, ...]], ...]
    exported: tuple[tuple[str, tuple[tuple[str, bool], ...]], ...]
    defined: tuple[tuple[str, tuple[str, ...]], ...]
    requirements: tuple[tuple[str, str], ...]
    dev_requirements: tuple[tuple[str, str], ...]
    copied: str
    style: str
    root_name: str
    lock: bool
    language: str = "javascript"
    bundled: bool = False

    @property
    def import_name(self) -> str:
        """Return the name other code imports the package by, which is its npm name."""
        return self.dist

    @property
    def old_module(self) -> str:
        """Return the old path the shims keep working."""
        return self.candidate

    @property
    def source(self) -> str:
        """Return the folder that holds the package's code."""
        return f"{self.folder}/src"

    @property
    def dependencies(self) -> tuple[str, ...]:
        """Return each dependency as name@range, for the report."""
        return tuple(f"{name}@{wanted}" for name, wanted in self.requirements)

    @property
    def typescript(self) -> bool:
        """Say whether the module holds TypeScript, so its index file is TypeScript too."""
        return any(path.endswith(TYPESCRIPT_SUFFIXES) for path in self.shims())

    @property
    def index_path(self) -> str:
        """Return the package's entry file, which re-exports exactly the public names."""
        shims = self.shims()
        if self.typescript:
            return f"{self.source}/index.ts"
        return f"{self.source}/index.mjs" if shims and all(path.endswith(".mjs") for path in shims) else \
            f"{self.source}/index.js"

    def new_path(self, old: str) -> str:
        """Return where one file of the module lives inside the package."""
        if not self.directory:
            return f"{self.source}/{old.rpartition('/')[2]}"
        return f"{self.source}/{self.candidate.rpartition('/')[2]}/{old[len(self.candidate) + 1:]}"

    def shims(self) -> list[str]:
        """Return the old files that keep their path as a re-export. Test files move and leave nothing behind."""
        return own_files(self.candidate, self.directory, self.files)


def own_files(candidate: str, directory: bool, files: tuple[str, ...] | list[str]) -> list[str]:
    """Return a module's files that are not tests. Inside a directory only the part below it counts."""
    return [path for path in files if not is_test_path(path[len(candidate):] if directory else path)]


def js_package_spec(root: Path, scan: PackageScan, facts: Facts) -> JsSpec:
    """Work out the package for an agreed JS or TS candidate, or raise ApplyRefused and change nothing."""
    unit = facts.unit
    _refuse_on(_other_manager(root))
    manifest = _root_manifest(root)
    module = _module_facts(root, scan, unit)
    _refuse_on(_commonjs(unit, module))
    dist, folder = _names(root, manifest, scan, unit)
    names = _interface(unit, facts, module)
    homes = _homes(scan, unit, names, module)
    types = frozenset(name for home, listed in homes for name in listed if _exports(module, home).get(name))
    requirements = _requirements(manifest, sorted(facts.third_party), unit.name)
    _refuse_on(_workspace_problem(root, folder, dist))
    shims = own_files(unit.name, unit.directory, unit.files)
    exported = tuple((path, tuple(sorted(_exports(module, path).items()))) for path in shims)
    defined = tuple((path, tuple(module[path]["defined"])) for path in shims)
    copied = json.dumps({key: manifest[key] for key in _COPIED_KEYS if key in manifest})
    lock = (root / "package-lock.json").is_file()
    if lock and npm_command() is None:
        raise ApplyRefused("The repository has a package-lock.json, but npm is not installed, so Seams could not keep "
                           "the lock file up to date. Install npm, then run seams apply again. Nothing was changed.", 2)
    return JsSpec(unit.name, unit.directory, tuple(unit.files), dist, folder,
                  scan.uses.get(unit.name) or NO_DESCRIPTION, names, types, homes, exported, defined,
                  tuple(requirements), tuple(_dev_requirements(manifest, scan, unit)), copied,
                  _style(root, scan, unit), str(manifest.get("name") or _npm_part(root.name) or "workspace"), lock)


def js_moves(spec: JsSpec) -> list[Move]:
    """Describe the package as moves, so the proof compares every definition and follows every old export."""
    return [Move(spec.dist, spec.use, spec.new_path(path), ((path, names),) if names else ())
            for path, names in spec.defined]


def npm_command() -> str | None:
    """Return npm from the PATH or from beside the Node Seams runs, or None when there is none."""
    from shutil import which

    from codeseams.js_files.js_helper import NodeMissing, find_node

    found = which("npm")
    if found:
        return found
    try:
        beside = Path(find_node()).parent / "npm"
    except NodeMissing:
        return None
    return str(beside) if beside.is_file() else None


def _refuse_on(problem: str | None) -> None:
    """Refuse the apply with exit 1 when a check found a problem."""
    if problem:
        raise ApplyRefused(f"{problem} Nothing was changed.", 1)


def _other_manager(root: Path) -> str | None:
    """Say which other package manager the repository uses, since Seams makes npm workspaces only."""
    for name, manager in _OTHER_MANAGERS:
        if (root / name).is_file():
            return (f"This repository uses {manager} ({name} is there). Seams makes npm workspaces only, so it did "
                    "not make the package.")
    return None


def _root_manifest(root: Path) -> dict:
    """Read the root package.json, or return an empty object when there is none."""
    path = root / "package.json"
    if not path.is_file():
        return {}
    try:
        return read_manifest(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, NpmWorkspaceError) as error:
        raise ApplyRefused(f"Seams could not read package.json ({error}). Nothing was changed.", 2) from error


def _module_facts(root: Path, scan: PackageScan, unit: Unit) -> dict[str, dict[str, Any]]:
    """Ask the Node helper what each file of the module exports and defines."""
    base, aliases = alias_settings(root)
    answer = run_helper("package_module", {
        "files": [{"path": path, "text": scan.texts[path]} for path in unit.files if path in scan.texts],
        "known": sorted(scan.texts), "config": {"base": base, "aliases": aliases}})
    found = {item["path"]: item for item in answer["files"]}
    broken = sorted(path for path, item in found.items() if "error" in item)
    if broken:
        raise ApplyRefused(f"{broken[0]} does not parse, so Seams cannot read its exports. Nothing was changed.", 1)
    return found


def _exports(module: dict[str, dict[str, Any]], path: str) -> dict[str, bool]:
    """Return the names a file exports, each with whether it is only a type."""
    return {item["name"]: item["type"] for item in module.get(path, {}).get("exports", [])}


def _commonjs(unit: Unit, module: dict[str, dict[str, Any]]) -> str | None:
    """Refuse a module that uses CommonJS, since its old path cannot re-export names one by one."""
    for path in unit.files:
        item = module.get(path, {})
        if not is_test_path(path) and item.get("commonjs") and not item.get("esm"):
            return (f"{path} uses CommonJS (module.exports), and Seams makes packages from ES modules only. Change "
                    "it to export and import, commit, and run seams apply again.")
    return None


def _unit_stem(unit: Unit) -> str:
    """Return a module's short name, such as money for src/money.ts or textkit for src/textkit."""
    last = unit.name.rpartition("/")[2]
    return last if unit.directory else posixpath.splitext(last)[0]


def _npm_part(text: str) -> str:
    """Turn a name such as priceUtils or Price_Utils into a valid npm name part, such as price-utils."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", text).lower()
    return re.sub(r"[^a-z0-9._~-]+", "-", spaced).strip("-._")


def _names(root: Path, manifest: dict, scan: PackageScan, unit: Unit) -> tuple[str, str]:
    """Name the package after the root package and the module, such as shop-money, and refuse on any clash."""
    raw = str(manifest.get("name") or root.name)
    scope, _, base = raw.partition("/") if raw.startswith("@") and "/" in raw else ("", "", raw)
    base, own = _npm_part(base), _npm_part(_unit_stem(unit))
    joined = own if not base or own == base or own.startswith(base + "-") else f"{base}-{own}"
    dist = f"{scope.lower()}/{joined}" if scope else joined
    if not own or not _NPM_NAME.match(dist) or len(dist) > _NPM_NAME_LIMIT:
        raise ApplyRefused(f"The package name {dist} made from {unit.name} is not a valid npm name. Rename the "
                           "module, then run seams apply again. Nothing was changed.", 1)
    folder = f"{PACKAGES_FOLDER}/{joined}"
    clash = _clash(root, manifest, scan, dist, folder)
    if clash:
        raise ApplyRefused(f"The new package would be called {dist}, but {clash}. Nothing was changed.", 1)
    return dist, folder


def _clash(root: Path, manifest: dict, scan: PackageScan, dist: str, folder: str) -> str:
    """Say why the name is taken, or return an empty string. No registry is asked."""
    if dist == manifest.get("name"):
        return "the root package already has that name"
    if (root / folder).exists():
        return f"{folder} already exists"
    if dist in scan.builtins:
        return "Node has a built-in module with that name"
    if dist in _declared(manifest):
        return "the root package.json already depends on a package with that name"
    for path in _manifests(root):
        try:
            name = read_manifest(path.read_text(encoding="utf-8")).get("name")
        except (OSError, UnicodeDecodeError, NpmWorkspaceError):
            continue
        if name == dist:
            return f"{path.parent.relative_to(root).as_posix()} already uses it"
    return ""


def _manifests(root: Path) -> list[Path]:
    """Return every package.json below the root, leaving out node_modules and hidden folders."""
    found = []
    for folder, children, files in os.walk(root):
        children[:] = sorted(child for child in children if child != "node_modules" and not child.startswith("."))
        if "package.json" in files and Path(folder) != root:
            found.append(Path(folder) / "package.json")
    return found


def _interface(unit: Unit, facts: Facts, module: dict[str, dict[str, Any]]) -> tuple[str, ...]:
    """Return the public names. Using a file of the module as a whole adds no name, so it is left out."""
    from codeseams.packaging.package_js import _stem

    exported = {name for path in unit.files if not is_test_path(path) for name in _exports(module, path)}
    stems = {_stem(path) for path in unit.files}
    names = {name for name in facts.names if name in exported or name not in stems}
    if not names:
        raise ApplyRefused(f"Other code uses {unit.name} only as a whole module, so the package would export no "
                           "names. Nothing was changed.", 1)
    return tuple(sorted(names))


def _homes(scan: PackageScan, unit: Unit, names: tuple[str, ...],
           module: dict[str, dict[str, Any]]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Return, for each file of the module, the public names the package's index takes from it.

    A name the module's main file exports comes from there. In a directory module any other name comes from the one
    file outside code imports it from, or apply refuses.
    """
    head = head_file(unit)
    taken = _name_files(scan, unit)
    found: dict[str, list[str]] = {}
    for name in names:
        options = {head} if name in _exports(module, head) else set()
        if not options and unit.directory:
            options = {path for path in taken.get(name, set()) if name in _exports(module, path)}
        if len(options) != 1:
            said = (f"Other code imports {name} from {unit.name}, which does not export it." if not unit.directory
                    else f"Seams could not tell which file of {unit.name} gives {name}.")
            raise ApplyRefused(f"{said} Nothing was changed.", 1)
        found.setdefault(options.pop(), []).append(name)
    return tuple(sorted((path, tuple(sorted(listed))) for path, listed in found.items()))


def _name_files(scan: PackageScan, unit: Unit) -> dict[str, set[str]]:
    """Map each name outside code imports from the module to the module files it imports it from."""
    found: dict[str, set[str]] = {}
    for path, refs in scan.refs.items():
        if unit.holds(path) or is_test_path(path):
            continue
        for ref in refs:
            if ref.target is not None and unit.holds(ref.target):
                for name in ref.names:
                    found.setdefault(name, set()).add(ref.target)
    return found


def _declared(manifest: dict) -> dict[str, str]:
    """Return every package the root package.json lists with its version range, the first section winning."""
    declared: dict[str, str] = {}
    for section in _SECTIONS:
        table = manifest.get(section)
        if isinstance(table, dict):
            for name, wanted in table.items():
                if isinstance(wanted, str):
                    declared.setdefault(name, wanted)
    return declared


def _requirements(manifest: dict, imports: list[str], module: str) -> list[tuple[str, str]]:
    """Return a version range for each package the module imports, copied from the root package.json, or refuse."""
    declared = _declared(manifest)
    missing = [name for name in imports if name not in declared]
    if missing:
        raise ApplyRefused(f"{module} imports {', '.join(missing)}, which the root package.json does not list, so "
                           f"Seams cannot say which version the package needs. Add "
                           f"{'them' if len(missing) != 1 else 'it'} to dependencies, commit, and run seams apply "
                           "again. Nothing was changed.", 1)
    return [(name, declared[name]) for name in imports]


def _dev_requirements(manifest: dict, scan: PackageScan, unit: Unit) -> list[tuple[str, str]]:
    """Return the packages only the module's own test files import, with the root's ranges, for devDependencies."""
    declared = _declared(manifest)
    tests = [path for path in unit.files if is_test_path(path)]
    wanted = {ref.external for path in tests for ref in scan.refs.get(path, [])
              if ref.external and ref.external not in scan.builtins}
    runtime = {ref.external for path in unit.files if not is_test_path(path) for ref in scan.refs.get(path, [])}
    return [(name, declared[name]) for name in sorted(wanted - runtime) if name in declared]


def _workspace_problem(root: Path, folder: str, dist: str) -> str | None:
    """Try the root package.json edit on a copy of the text, so a file Seams cannot edit refuses up front."""
    path = root / "package.json"
    try:
        add_npm_member(path.read_text(encoding="utf-8") if path.is_file() else None, folder, dist, START_VERSION,
                       "workspace")
    except (OSError, UnicodeDecodeError, NpmWorkspaceError) as error:
        return f"{error}".rstrip(".") + "."
    return None


def _style(root: Path, scan: PackageScan, unit: Unit) -> str:
    """Return how outside code spells imports of the module: bare, exact or with the built extension such as .js."""
    resolver = SpecifierResolver(root, set(scan.texts))
    for path in sorted(scan.files):
        if unit.holds(path):
            continue
        for item in scan.files[path]["imports"]:
            specifier = item["from"]
            target = resolver.resolve(path, specifier)
            if target is None or not unit.holds(target):
                continue
            written = (posixpath.normpath(posixpath.join(posixpath.dirname(path), specifier))
                       if specifier.startswith(".") else resolver.aliased_path(specifier))
            if written:
                return style_of(written, target)
    return "bare"


def style_of(written: str, target: str) -> str:
    """Say how a written path names its file: exact, bare or with the built extension it gives, such as .js."""
    if written == target:
        return "exact"
    extension = posixpath.splitext(written)[1]
    if extension and target.startswith(written[:-len(extension)] + ".") and \
            posixpath.splitext(target)[1] in _SWAPS.get(extension, ()):
        return extension
    return "bare"
