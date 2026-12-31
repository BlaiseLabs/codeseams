"""Write the text of a new package's pyproject.toml and README, and of the shims that keep old paths working."""

from __future__ import annotations

import json

from codeseams.packaging.package_spec import START_VERSION, Spec
from codeseams.package_map.package_text import NO_DESCRIPTION


def _toml_string(value: str) -> str:
    """Spell a TOML basic string. JSON escapes are valid TOML escapes."""
    return json.dumps(value, ensure_ascii=False)


def pyproject_text(spec: Spec) -> str:
    """Return the package's pyproject.toml with its name, version and dependencies."""
    lines = ["[build-system]", 'requires = ["hatchling"]', 'build-backend = "hatchling.build"', "",
             "[project]", f"name = {_toml_string(spec.dist)}", f"version = {_toml_string(START_VERSION)}",
             f"description = {_toml_string(spec.use)}", 'readme = "README.md"']
    if spec.requires_python:
        lines.append(f"requires-python = {_toml_string(spec.requires_python)}")
    if spec.dependencies:
        lines += ["dependencies = [", *(f"    {_toml_string(item)}," for item in spec.dependencies), "]"]
    else:
        lines.append("dependencies = []")
    lines += ["", "[tool.hatch.build.targets.wheel]", f'packages = ["src/{spec.import_name}"]', ""]
    return "\n".join(lines)


def readme_text(spec: Spec) -> str:
    """Return the README. It says what the package is for, when to use it and its public names."""
    purpose = spec.use if spec.use != NO_DESCRIPTION else (
        f"No description yet. The module {spec.candidate} had no docstring to take one from.")
    count = len(spec.names)
    needs = ", ".join(spec.dependencies) if spec.dependencies else "only the standard library"
    lines = [f"# {spec.dist}", "", "## Purpose", "", purpose, "", "## When to use", "",
             (f"Use it when your code needs {_listed(spec.names)}. Import it as `import {spec.import_name}`. "
             f"It needs {needs}."), "",
             "## Public names", "", (f"The package exports {count} name{'s' if count != 1 else ''}, listed in "
             f"`{spec.import_name}.__all__`."), "", *(f"- `{name}`" for name in spec.names), "",
             "## Old import path", "",
             (f"This code used to live in `{spec.candidate}`. Importing `{spec.old_module}` still works and gives "
             f"the same objects, with a DeprecationWarning that names `{spec.import_name}`. New code should import "
             f"from `{spec.import_name}`."), ""]
    return "\n".join(lines)


def _listed(names: tuple[str, ...]) -> str:
    """Join names as `a`, `b` and `c`."""
    quoted = [f"`{name}`" for name in names]
    return quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} and {quoted[-1]}"


def shim_text(old_module: str, new_module: str) -> str:
    """Return an old file that re-exports the moved module and warns with the new path.

    Every name the new module has, private ones too, is reached through module __getattr__, so old.X is new.X.
    The old __all__ is the new one.
    """
    message = f"{old_module} moved to {new_module}. Import from {new_module} instead."
    return f'''"""Old path of {new_module}. It re-exports the package and warns, so imports from before the move work."""

import warnings as _warnings

import {new_module} as _moved
from {new_module} import *  # noqa: F401,F403

if hasattr(_moved, "__all__"):
    __all__ = list(_moved.__all__)

_warnings.warn({json.dumps(message)}, DeprecationWarning, stacklevel=2)


def __getattr__(name, _moved=_moved):
    """Hand every other name to the package, so the old path gives the same objects."""
    return getattr(_moved, name)


del _warnings, _moved
'''
