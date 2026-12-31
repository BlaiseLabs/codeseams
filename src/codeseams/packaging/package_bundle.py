"""Make folders a package of their own that the main package still carries, so nothing new has to be put on PyPI.

The code keeps its import name, so no import changes anywhere. It moves to packages/NAME/src with its own pyproject.toml,
and the main package lists that folder as part of itself. One install gives everything. Someone who wants only that part
installs it straight from the repository.
"""

from __future__ import annotations

import posixpath
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from codeseams.applying.apply import ApplyRefused, git
from codeseams.moves.move_paths import canonical_name
from codeseams.packaging.package_checks import dependencies
from codeseams.packaging.package_files import _toml_string
from codeseams.packaging.package_index import STDLIB, SourceIndex, build_index, is_test_file, is_test_path, references
from codeseams.packaging.package_make import PackageError
from codeseams.packaging.package_spec import PACKAGES_FOLDER, START_VERSION, _root_data
from codeseams.package_map.package_text import NO_DESCRIPTION, written_use
from codeseams.packaging.packages import used_names
from codeseams.proving.proof import Check
from codeseams.proving.proof_commands import tail
from codeseams.proving.standalone_env import Clock, InstallFailed, TimedOut, clean_environment, env_python
from codeseams.package_map.workspace_toml import (
    WorkspaceError,
    _append_table,
    _append_to_array,
    _insert_after_header,
    _table_span,
    normalize,
    read,
)

WHEEL, SDIST, HATCH = "tool.hatch.build.targets.wheel", "tool.hatch.build.targets.sdist", "tool.hatch.build"
PYTEST = "tool.pytest.ini_options"
STEP = "installs alone"
WHOLE_STEP = "one install has it all"
TIMEOUT = 300
SHOWN = 12
_EXTENDS = ("from pkgutil import extend_path\n\n# Parts of this package live in packages/, each a package of its own. This lets Python "
            "find them all.\n__path__ = extend_path(__path__, __name__)\n")
_LOAD = ("import importlib, sys\nfor name in sys.argv[1:]:\n    importlib.import_module(name)\nprint(len(sys.argv) - 1)\n")


@dataclass(frozen=True)
class Bundle:
    """Everything needed to make one package the main one carries."""

    dist: str
    units: tuple[str, ...]
    files: tuple[str, ...]
    top: str
    main: str
    use: str
    modules: tuple[str, ...]
    offers: tuple[tuple[str, str], ...]
    requirements: tuple[str, ...]
    siblings: tuple[tuple[str, str], ...]
    plugins: tuple[tuple[str, str, str], ...]
    requires_python: str | None
    license: str | None
    url: str
    tests: tuple[str, ...]
    language: str = "python"

    @property
    def folder(self) -> str:
        """Return the package's folder, such as packages/shop-money."""
        return f"{PACKAGES_FOLDER}/{self.dist}"

    def new_path(self, old: str) -> str:
        """Return where a file lives afterwards. Its place below the src folder stays the same."""
        return f"{self.folder}/src/{old[len(self.top) + 1 if self.top else 0:]}"

    @property
    def carried(self) -> str:
        """Return the folder the main package lists as part of itself."""
        return self.new_path(self.main)

    def install(self) -> str:
        """Return the command that installs only this package."""
        return f'pip install "{self.dist} @ git+{self.url}#subdirectory={self.folder}"' if self.url else f"pip install ./{self.folder}"


def bundle_spec(root: Path, settings: object, wanted: list[str]) -> Bundle:
    """Work out the package, or raise ApplyRefused and change nothing."""
    data, index = _root_data(root), build_index(root, settings)
    if "hatchling" not in str(data.get("build-system", {}).get("build-backend", "")):
        raise _no("The main package has to be built with hatchling, since its settings can list folders from several places. Without "
                  "--bundled, Seams makes a separate package with any build tool.")
    units = [_unit(index, name) for name in wanted]
    files = [path for path in index.trees if any(path == unit or path.startswith(f"{unit}/") for unit in units)]
    main = posixpath.dirname(units[0])
    if any(posixpath.dirname(unit) != main for unit in units) or f"{main}/__init__.py" not in index.trees:
        raise _no(f"{', '.join(units)} must sit directly in one folder with an __init__.py, the main package's.")
    needs, outside, third_party = _needs(index, files, main)
    if outside:
        raise _no(f"{units[0]} still uses {', '.join(outside[:5])}{' and more' if len(outside) > 5 else ''}. Make {'those' if len(outside) > 1 else 'that'} "
                  "a package first, or bring it along with --with.", 1)
    head = next((path for path in (f"{units[0]}/__init__.py", units[0]) if path in index.trees), files[0])
    dist = f"{normalize(posixpath.basename(main))}-{normalize(posixpath.basename(units[0]).removesuffix('.py'))}"
    if (root / PACKAGES_FOLDER / dist).exists():
        raise _no(f"{PACKAGES_FOLDER}/{dist} already exists.", 1)
    modules = tuple(canonical_name(root, path) for path in files if not is_test_path(path))
    folders = {name: folder for folder, name in index.homes.items()}
    project = data.get("project", {})
    return Bundle(dist, tuple(units), tuple(files), posixpath.dirname(main), main,
                  written_use(index.texts[head], index.trees[head]) or NO_DESCRIPTION, modules, _offers(root, index, files),
                  tuple(dependencies(data, third_party, units[0])), tuple((name, folders[name]) for name in needs), _plugins(project, modules),
                  project.get("requires-python"), project.get("license") if isinstance(project.get("license"), str) else None,
                  _url(root, project), _own_tests(index, files))


def _no(message: str, code: int = 2) -> ApplyRefused:
    return ApplyRefused(f"{message} Nothing was changed.", code)


def _unit(index: SourceIndex, wanted: str) -> str:
    """Return the folder or file a name such as models or src/shop/models stands for."""
    wanted = wanted.strip().rstrip("/")
    options = {path for path in index.trees if not index.package_of(path)} | {
        posixpath.dirname(path) for path in index.trees if path.endswith("__init__.py") and not index.package_of(path)}
    found = sorted(item for item in options if item == wanted or item.endswith((f"/{wanted}", f"/{wanted}.py")) and not is_test_path(item))
    exact = [item for item in found if item == wanted]
    folders = [item for item in found if not item.endswith(".py")]
    chosen = exact or (folders if len(folders) == 1 else found)
    if len(chosen) != 1:
        raise _no(f"There is no folder or file called {wanted}." if not chosen else f"{wanted} could be {' or '.join(chosen)}. Give the full path.", 1)
    return chosen[0]


def _needs(index: SourceIndex, files: list[str], main: str) -> tuple[list[str], list[str], list[str]]:
    """Return the packages in this project the files need, the loose files they need, and the outside packages."""
    packages, outside, external = set(), set(), set()
    for path in files:
        for ref in references(index, path):
            if ref.external:
                external.add(ref.external)
            elif ref.target and ref.target not in files:
                home = index.package_of(ref.target)
                packages.add(home) if home else outside.add(ref.target)
    return sorted(packages), sorted(outside), sorted(external - STDLIB)


def _offers(root: Path, index: SourceIndex, files: list[str]) -> tuple[tuple[str, str], ...]:
    """Return each name the rest of the project takes from the files, with the module it comes from."""
    found = set()
    for path in index.trees:
        if path in files or is_test_path(path):
            continue
        for ref in references(index, path):
            if ref.target in files:
                found.update((canonical_name(root, ref.target), name) for name in used_names(index, path, ref)
                             if not name.startswith("_") and name != Path(ref.target).stem)
    return tuple(sorted(found))


def _own_tests(index: SourceIndex, files: list[str]) -> tuple[str, ...]:
    """Return the test files that need nothing of the project but these files."""
    found = []
    for path in index.trees:
        if is_test_file(path) and path not in files:
            targets = {ref.target for ref in references(index, path) if ref.target}
            if targets and targets <= set(files):
                found.append(path)
    return tuple(found)


def _plugins(project: dict, modules: tuple[str, ...]) -> tuple[tuple[str, str, str], ...]:
    """Return the entry points that lead into the package, which it has to state itself when it is installed alone."""
    return tuple((group, name, str(place)) for group, table in project.get("entry-points", {}).items() for name, place in table.items()
                 if str(place).partition(":")[0] in modules)


def _url(root: Path, project: dict) -> str:
    """Return the repository's https address from the project's links or git, with no login in it."""
    links = {key.lower(): str(value) for key, value in project.get("urls", {}).items()}
    written = next((links[key] for key in ("repository", "source", "source code", "homepage") if key in links and "git" in links[key]), "")
    if not written:
        try:
            written = git(root, "remote", "get-url", "origin").strip()
        except ApplyRefused:
            return ""
    found = re.match(r"(?:https?://|ssh://)?(?:[^@/]+@)?([\w.-]+\.[a-z]+)[:/](.+?)(?:\.git)?/?$", written)
    return f"https://{found[1]}/{found[2]}" if found else ""


def make_bundle(work: Path, spec: Bundle) -> None:
    """Make the package inside *work*. Its code moves as it is, and only settings and one line of the main package change."""
    for unit in spec.units:
        target = work / spec.new_path(unit)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(work / unit), str(target))
    (work / spec.folder / "pyproject.toml").write_text(pyproject_text(spec), encoding="utf-8")
    (work / spec.folder / "README.md").write_text(readme_text(spec), encoding="utf-8")
    opener = work / spec.main / "__init__.py"
    text = opener.read_text(encoding="utf-8")
    if "extend_path" not in text:
        opener.write_text(f"{text.rstrip()}\n\n{_EXTENDS}" if text.strip() else _EXTENDS, encoding="utf-8")
    path = work / "pyproject.toml"
    try:
        path.write_text(root_text(path.read_text(encoding="utf-8"), spec), encoding="utf-8")
    except WorkspaceError as error:
        raise PackageError(f"{error} The package was not made.") from error


def root_text(text: str, spec: Bundle) -> str:
    """Return the main pyproject.toml with the new folder listed wherever the main package's own folder counts."""
    source = f"{spec.folder}/src"
    text = _listed(text, WHEEL, "packages", spec.carried, [spec.main])
    text = _listed(text, HATCH, "dev-mode-dirs", source, [spec.top or "."])
    data = read(text)
    if "include" in data.get("tool", {}).get("hatch", {}).get("build", {}).get("targets", {}).get("sdist", {}):
        text = _listed(text, SDIST, "include", f"/{PACKAGES_FOLDER}", [])
    if "pythonpath" in data.get("tool", {}).get("pytest", {}).get("ini_options", {}):
        text = _listed(text, PYTEST, "pythonpath", source, [])
    return text


def _listed(text: str, table: str, key: str, value: str, first: list[str]) -> str:
    """Add *value* to a list in the settings, making the list with *first* when it is not there."""
    data = read(text)
    for part in table.split("."):
        data = data.get(part, {})
    if isinstance(data.get(key), list):
        return text if value in data[key] else _append_to_array(text, table, key, value)
    if key in data:
        raise WorkspaceError(f"{key} in [{table}] is not a list.")
    line = f"{key} = [{', '.join(_toml_string(item) for item in dict.fromkeys([*first, value]))}]"
    return _append_table(text, table, line) if _table_span(text, table) is None else _insert_after_header(text, table, line)


def pyproject_text(spec: Bundle) -> str:
    """Return the package's own pyproject.toml. Packages it needs come from the same repository."""
    near = [f"{name} @ git+{spec.url}#subdirectory={folder}" if spec.url else name for name, folder in spec.siblings]
    needs = [*near, *spec.requirements]
    lines = ["[build-system]", 'requires = ["hatchling"]', 'build-backend = "hatchling.build"', "", "[project]",
             f"name = {_toml_string(spec.dist)}", f"version = {_toml_string(START_VERSION)}", f"description = {_toml_string(spec.use)}",
             'readme = "README.md"']
    lines += [f"license = {_toml_string(spec.license)}"] if spec.license else []
    lines += [f"requires-python = {_toml_string(spec.requires_python)}"] if spec.requires_python else []
    lines += ["dependencies = [", *(f"  {_toml_string(item)}," for item in needs), "]"] if needs else ["dependencies = []"]
    for group in dict.fromkeys(group for group, _, _ in spec.plugins):
        lines += ["", f"[project.entry-points.{_toml_string(group)}]",
                  *(f"{name} = {_toml_string(place)}" for table, name, place in spec.plugins if table == group)]
    lines += ["", f"[{WHEEL}]", f'packages = ["src/{spec.main[len(spec.top) + 1 if spec.top else 0:]}"]']
    lines += ["", "# The packages it needs live in this repository, so they are named by address.", "[tool.hatch.metadata]",
              "allow-direct-references = true"] if near and spec.url else []
    return "\n".join(lines) + "\n"


def readme_text(spec: Bundle) -> str:
    """Return the README. It says what the package is for, how to get only it and what it offers."""
    main = normalize(posixpath.basename(spec.main))
    purpose = spec.use if spec.use != NO_DESCRIPTION else "No description yet."
    by_module: dict[str, list[str]] = {}
    for module, name in spec.offers:
        by_module.setdefault(module, []).append(name)
    offers = [f"- `{module}` gives {', '.join(f'`{name}`' for name in names[:SHOWN])}{' and more' if len(names) > SHOWN else ''}"
              for module, names in by_module.items()]
    needs = [*(name for name, _ in spec.siblings), *spec.requirements]
    return "\n".join([f"# {spec.dist}", "", "## Purpose", "", purpose, "", "## Install", "",
                      f"It comes with `{main}`, so if you have that you have this. To get only this part, install it from the repository.", "",
                      "```", spec.install(), "```", "", f"It needs {', '.join(f'`{item}`' for item in needs) if needs else 'only the standard library'}.", "",
                      "## What it offers", "", *(offers or [f"- `{module}`" for module in spec.modules]), ""])


def alone_check(work: Path, spec: Bundle, python: str, timeout: float = TIMEOUT) -> Check:
    """Install the package with nothing else of the project and load every file of it."""
    said, status = _in_scratch(lambda scratch, clock: _load_alone(work, spec, python, scratch, clock), timeout)
    return Check(STEP, status, said)


def whole_check(work: Path, spec: Bundle, timeout: float = TIMEOUT) -> Check:
    """Build the main package and look inside. It must hold every file the package holds."""
    said, status = _in_scratch(lambda scratch, clock: _look_inside(work, spec, scratch, clock), timeout)
    return Check(WHOLE_STEP, status, said)


def _in_scratch(job: object, timeout: float) -> tuple[str, str]:
    scratch = Path(tempfile.mkdtemp(prefix="seams-bundle-"))
    clock = Clock(timeout)
    try:
        return job(scratch, clock)
    except TimedOut:
        return f"timed out after {timeout:g} s.", "fail"
    except InstallFailed as error:
        return str(error), "skipped offline" if error.offline else "fail"
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _uv(scratch: Path, clock: Clock, *arguments: str, cwd: Path | None = None) -> None:
    from codeseams.proving.standalone_env import _checked, _uv_environment

    uv = shutil.which("uv")
    if uv is None:
        raise InstallFailed("uv is not installed, so Seams could not try the package on its own. Install uv, then run seams apply again.")
    _checked(clock.run([uv, *arguments], cwd or scratch, _uv_environment()), f"uv {arguments[0]}")


def _load_alone(work: Path, spec: Bundle, python: str, scratch: Path, clock: Clock) -> tuple[str, str]:
    """Install from copies, where the packages it needs are taken from this checkout and not from the internet."""
    for path in (work / PACKAGES_FOLDER).glob("*/pyproject.toml"):
        copy = scratch / PACKAGES_FOLDER / path.parent.name
        shutil.copytree(path.parent, copy, ignore=shutil.ignore_patterns("__pycache__", "node_modules", ".venv"))
        text = path.read_text(encoding="utf-8")
        here = re.sub(r"git\+https://[^#\"]+#subdirectory=", f"file://{scratch.as_posix()}/", text)
        (copy / "pyproject.toml").write_text(here, encoding="utf-8")
    env = scratch / "env"
    near = [str(scratch / folder) for _, folder in spec.siblings]
    _uv(scratch, clock, "venv", "--offline", "--quiet", "--python", python, str(env))
    _uv(scratch, clock, "pip", "install", "--offline", "--quiet", "--python", str(env_python(env)), str(scratch / spec.folder), *near)
    ran = clock.run([str(env_python(env)), "-I", "-c", _LOAD, *spec.modules], scratch, clean_environment())
    if not ran.passed:
        return f"It installed, but a file did not load. {tail(ran)}", "fail"
    return f"It installed with nothing else of the project, and all {len(spec.modules)} files loaded.", "pass"


def _look_inside(work: Path, spec: Bundle, scratch: Path, clock: Clock) -> tuple[str, str]:
    _uv(scratch, clock, "build", "--offline", "--quiet", "--wheel", "--out-dir", str(scratch / "out"), str(work))
    with zipfile.ZipFile(next((scratch / "out").glob("*.whl"))) as wheel:
        names = set(wheel.namelist())
    cut = len(f"{spec.folder}/src/")
    missing = [path for path in (spec.new_path(path)[cut:] for path in spec.files) if path not in names]
    if missing:
        return f"The main package would leave out {', '.join(missing[:5])}.", "fail"
    return f"The main package built with all {len(spec.files)} files inside, so one install still gives everything.", "pass"
