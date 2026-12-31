"""Check a hand-edited module plan against the code, with no model and no network."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from codeseams.planning.module_cycles import import_cycles
from codeseams.planning.plan import Definition, definitions_in
from codeseams.planning.vague_names import allowed_vague, refusals, vague_words

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - used only on Python 3.10
    import tomli as tomllib

_LINE = re.compile(r"line (\d+)")


class PlanFileError(Exception):
    """The plan file is missing, is not TOML or lacks a required field."""


@dataclass(frozen=True)
class Module:
    """One module as the developer wrote it in the plan file."""

    name: str
    purpose: str
    members: tuple[str, ...]
    allow_vague: bool = False


@dataclass
class CheckResult:
    """Problems make the plan invalid. Warnings are shown but do not fail it."""

    definitions: int
    modules: int
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    allowed_vague: list[str] = field(default_factory=list)
    label_problems: list[str] = field(default_factory=list)
    move_problems: list[str] = field(default_factory=list)
    unsure_modules: set[str] = field(default_factory=set)

    def code_problems(self) -> list[str]:
        """Return the problems with where definitions go and how modules import each other.

        Names are left out, and so are modules one file cannot hold, which only a hand edit can fix.
        """
        left_out = set(self.label_problems) | set(self.move_problems)
        return [problem for problem in self.problems if problem not in left_out]


def read_plan(path: Path) -> list[Module]:
    """Read the modules of a plan file, or raise PlanFileError naming what is wrong."""
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise PlanFileError(f"{path.name} was not found. Run seams plan first, or pass --plan FILE.") from error
    except (OSError, UnicodeDecodeError) as error:
        raise PlanFileError(f"{path.name} cannot be read. {error}") from error
    except tomllib.TOMLDecodeError as error:
        raise PlanFileError(f"{path.name} is not valid TOML at line {_error_line(error)}. {error}") from error
    modules = document.get("module", [])
    if not isinstance(modules, list):
        raise PlanFileError(f"{path.name} must hold its modules as [[module]] tables.")
    return [_module(value, index, path.name) for index, value in enumerate(modules, 1)]


def _error_line(error: Exception) -> str:
    """Return the line a TOML error points at, on every supported Python."""
    line = getattr(error, "lineno", None)
    if line:
        return str(line)
    match = _LINE.search(str(error))
    return match.group(1) if match else "unknown"


def _module(value: object, index: int, file_name: str) -> Module:
    """Check the shape of one [[module]] table and return it."""
    if not isinstance(value, dict):
        raise PlanFileError(f"Module {index} in {file_name} is not a table.")
    name, purpose, members = value.get("name"), value.get("purpose"), value.get("members")
    if not isinstance(name, str) or not name.strip():
        raise PlanFileError(f"Module {index} in {file_name} needs a name that is a string.")
    if not isinstance(purpose, str):
        raise PlanFileError(f"Module {name} in {file_name} needs a purpose that is a string, even an empty one.")
    if not isinstance(members, list) or not all(isinstance(member, str) for member in members):
        raise PlanFileError(f"Module {name} in {file_name} needs members as a list of strings.")
    allow = value.get("allow_vague", False)
    if not isinstance(allow, bool):
        raise PlanFileError(f"Module {name} in {file_name} has allow_vague set to something other than true or false.")
    return Module(name, purpose, tuple(members), allow)


def check_plan(root: Path, settings: object, modules: list[Module]) -> CheckResult:
    """Compare the plan with the definitions and imports of the unedited code."""
    skipped: dict[str, int] = {}
    definitions = definitions_in(root, settings, skipped)
    result = CheckResult(len(definitions), len(modules))
    result.warnings.extend(
        f"Warning. {path} cannot be parsed (line {line}), so its definitions are not checked."
        for path, line in sorted(skipped.items())
    )
    placements = _placements(modules)
    result.problems.extend(placement_problems(definitions, modules, skipped))
    result.move_problems = module_problems(modules)
    result.problems.extend(result.move_problems)
    result.unsure_modules = _unsure_modules(modules, placements, {item.identifier for item in definitions})
    words = vague_words(settings)
    result.label_problems = [*_label_problems(modules), *refusals(modules, words)]
    result.problems.extend(result.label_problems)
    result.allowed_vague = allowed_vague(modules, words)
    new, existing = import_cycles(definitions, placements)
    result.problems.extend(f"New import cycle {_arrow(cycle)}." for cycle in new)
    result.warnings.extend(
        f"Warning. The import cycle {_arrow(cycle)} is already in the code, so it does not fail the check."
        for cycle in existing
    )
    return result


def placement_problems(definitions: list[Definition], modules: list[Module], skipped: dict[str, int]) -> list[str]:
    """List definitions the plan leaves out, places twice or names but the code does not have."""
    placements = _placements(modules)
    known = {item.identifier for item in definitions}
    return [*_missing(definitions, placements), *_duplicated(placements), *_unknown(placements, known, skipped)]


def module_problems(modules: list[Module]) -> list[str]:
    """List modules one file cannot hold: two definitions with one name, or members from separate top folders."""
    return [problem for module in modules for problem in (*_same_names(module), *_spans(module))]


def _same_names(module: Module) -> list[str]:
    """List names that come from more than one file in a module. Names like __all__ stay in their file."""
    files: dict[str, set[str]] = {}
    for member in module.members:
        path, _, name = member.partition("::")
        name = name.partition("@")[0]
        if not (name.startswith("__") and name.endswith("__") and path.endswith(".py")):
            files.setdefault(name, set()).add(path)
    return [f"Module {module.name} has {len(paths)} definitions named {name}, in {_and(sorted(paths))}, and one "
            f"file cannot hold them. Put each in its own module, or rename {'one' if len(paths) == 2 else 'them'}."
            for name, paths in files.items() if len(paths) > 1]


def _spans(module: Module) -> list[str]:
    """List a module whose members sit in separate top-level folders, which import each other by separate names."""
    tops = sorted({_top_folder(member.partition("::")[0]) for member in module.members})
    if len(tops) < 2:
        return []
    return [(f"Module {module.name} mixes code from {_and(tops)}, which are separate top-level folders. Code in each "
            "is imported by its own name, so one new file cannot take the place of both. Split it into one module "
            "per folder.")]


def _top_folder(path: str) -> str:
    """Return the top-level folder of a repo-relative path, or the repository root for a file at the top."""
    return path.split("/")[0] if "/" in path else "the repository root"


def _unsure_modules(modules: list[Module], placements: dict[str, list[str]], known: set[str]) -> set[str]:
    """Return modules whose moves cannot be tried yet, since they list a member twice, an unknown one or a clash."""
    clashing = {module.name for module in modules if _same_names(module) or _spans(module)}
    unsure = {name for identifier, names in placements.items() if len(names) > 1 or identifier not in known
              for name in names}
    return clashing | unsure


def _placements(modules: list[Module]) -> dict[str, list[str]]:
    """Map each listed member to the modules that list it, once per listing."""
    result: dict[str, list[str]] = {}
    for module in modules:
        for member in module.members:
            result.setdefault(member, []).append(module.name)
    return result


def _source_file(identifier: str) -> str:
    """Return the file part of a path::name identifier."""
    return identifier.partition("::")[0]


def _missing(definitions: list[Definition], placements: dict[str, list[str]]) -> list[str]:
    """List definitions that are in the code but in no module."""
    return [
        f"{item.identifier} is missing. It is defined in {item.path} and no module lists it."
        for item in sorted(definitions, key=lambda item: item.identifier)
        if item.identifier not in placements
    ]


def _duplicated(placements: dict[str, list[str]]) -> list[str]:
    """List members placed more than once, with every module that lists them."""
    result = []
    for identifier, names in sorted(placements.items()):
        if len(names) < 2:
            continue
        where = f"twice in module {names[0]}" if len(set(names)) == 1 else f"in modules {_and(sorted(set(names)))}"
        result.append(f"{identifier} is duplicated. It is defined in {_source_file(identifier)} and listed {where}.")
    return result


def _unknown(placements: dict[str, list[str]], known: set[str], skipped: dict[str, int]) -> list[str]:
    """List members the plan names that the code does not define."""
    result = []
    for identifier, names in sorted(placements.items()):
        path = _source_file(identifier)
        if identifier in known or path in skipped:
            continue
        lister = f"Module {names[0]} lists" if len(set(names)) == 1 else f"Modules {_and(sorted(set(names)))} list"
        result.append(f"{identifier} is unknown. {lister} it, but {path} has no such definition.")
    return result


def _label_problems(modules: list[Module]) -> list[str]:
    """List placeholder names, empty purposes and names used twice."""
    result = []
    counts: dict[str, int] = {}
    for module in modules:
        counts[module.name] = counts.get(module.name, 0) + 1
        if module.name.startswith("unnamed_"):
            result.append(f"Module {module.name} still has a placeholder name. Give it a real one.")
        if module.name.startswith("__"):
            result.append(f"Module {module.name} starts with two underscores. Inside a class Python would read "
                          "it as a different name, so drop the leading underscores.")
        if not module.purpose.strip():
            result.append(f"Module {module.name} has an empty purpose. Say in one sentence what it is for.")
    result.extend(f"The name {name} is used by {count} modules." for name, count in counts.items() if count > 1)
    return result


def _arrow(cycle: list[str]) -> str:
    """Print a cycle as a -> b -> a."""
    return " -> ".join([*cycle, cycle[0]])


def _and(names: list[str]) -> str:
    """Join names in plain English."""
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
