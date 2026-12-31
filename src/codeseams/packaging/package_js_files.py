"""Write the text of a new npm package's package.json, index file and README, and the shims at its old paths."""

from __future__ import annotations

import json
import posixpath

from codeseams.packaging.package_js_spec import TYPESCRIPT_SUFFIXES, JsSpec
from codeseams.packaging.package_spec import START_VERSION
from codeseams.package_map.package_text import NO_DESCRIPTION

_RUNTIME = {".ts": ".js", ".tsx": ".js", ".mts": ".mjs", ".cts": ".cjs"}


def spell(importer: str, file: str, style: str) -> str:
    """Spell a relative import of *file* from *importer* in a style: exact, bare or a built extension such as .js."""
    stem, extension = posixpath.splitext(file)
    if style == "exact":
        written = file
    elif style == "bare":
        written = stem
    else:
        written = stem + (".jsx" if extension == ".tsx" and style == ".jsx" else _RUNTIME.get(extension, extension))
    relative = posixpath.relpath(written, posixpath.dirname(importer) or ".")
    return relative if relative.startswith(".") else f"./{relative}"


def manifest_text(spec: JsSpec) -> str:
    """Return the package's package.json: private, with its name, version, entry file and dependencies."""
    entry = "./" + spec.index_path[len(spec.folder) + 1:]
    data: dict[str, object] = {"name": spec.dist, "version": START_VERSION, "private": True}
    if spec.use != NO_DESCRIPTION:
        data["description"] = spec.use
    data.update(json.loads(spec.copied))
    data["main"] = entry
    if spec.typescript:
        data["types"] = entry
    data["exports"] = {".": entry}
    data["dependencies"] = dict(spec.requirements)
    if spec.dev_requirements:
        data["devDependencies"] = dict(spec.dev_requirements)
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def index_text(spec: JsSpec) -> str:
    """Return the entry file. It re-exports exactly the public names, types with `export type`."""
    lines = [f"// The public names of {spec.dist}. Other code imports these, and only these, from \"{spec.dist}\"."]
    for home, names in spec.homes:
        specifier = spell(spec.index_path, spec.new_path(home), spec.style)
        values = [name for name in names if name not in spec.types]
        types = [name for name in names if name in spec.types]
        if values:
            lines.append(f"export {{ {', '.join(values)} }} from \"{specifier}\";")
        if types:
            lines.append(f"export type {{ {', '.join(types)} }} from \"{specifier}\";")
    return "\n".join(lines) + "\n"


def shim_text(spec: JsSpec, old: str) -> str:
    """Return an old file that re-exports every name it used to export, each one tagged @deprecated."""
    specifier = spell(old, spec.new_path(old), spec.style)
    exported = dict(dict(spec.exported).get(old, ()))
    lines = [(f"// Old path of code that moved to the package {spec.dist}. It re-exports the moved code, so "
              "imports from before the move keep working.")]
    if not exported:
        return "\n".join([*lines, f"import \"{specifier}\";", ""])
    typed = old.endswith(TYPESCRIPT_SUFFIXES)
    values = sorted(name for name, is_type in exported.items() if not (typed and is_type))
    types = sorted(name for name, is_type in exported.items() if typed and is_type)
    for keyword, names in (("export", values), ("export type", types)):
        if names:
            lines.append(f"{keyword} {{")
            for name in names:
                lines += [f"  /** @deprecated {_moved_note(spec, old, name)} */", f"  {name},"]
            lines.append(f"}} from \"{specifier}\";")
    return "\n".join(lines) + "\n"


def _moved_note(spec: JsSpec, old: str, name: str) -> str:
    """Say where one name went: the package for a public name, its file inside the package for any other."""
    if name in spec.names:
        what = "the default export" if name == "default" else name
        return f"Moved to the package {spec.dist}. Import {what} from \"{spec.dist}\" instead."
    return (f"Moved to {spec.new_path(old)} in the package {spec.dist}, which does not export it. Code outside "
            f"{spec.dist} should stop using it.")


def readme_text(spec: JsSpec) -> str:
    """Return the README. It says what the package is for, when to use it and its public names."""
    purpose = spec.use if spec.use != NO_DESCRIPTION else (
        f"No description yet. The module {spec.candidate} had no leading comment to take one from.")
    count = len(spec.names)
    needs = ", ".join(spec.dependencies) if spec.requirements else "no other package"
    entry = spec.index_path[len(spec.folder) + 1:]
    lines = [f"# {spec.dist}", "", "## Purpose", "", purpose, "", "## When to use", "",
             (f"Use it when your code needs {_listed(spec.names)}. Import it with `{_example(spec)}`. "
              f"It needs {needs}."), "",
             "## Public names", "",
             (f"The package exports {count} name{'s' if count != 1 else ''}, from `{entry}`, the file its "
              "`exports` field points at."), "", *(f"- `{name}`" for name in spec.names), "",
             "## Old import path", "",
             (f"This code used to live in `{spec.candidate}`. Importing from that path still works and gives the "
              f"same definitions. Each name there is marked `@deprecated` and names `{spec.dist}`. New code should "
              f"import from `{spec.dist}`."), ""]
    return "\n".join(lines)


def _example(spec: JsSpec) -> str:
    """Write one import line that takes the package's names."""
    named = [name for name in spec.names if name != "default"]
    default = _identifier(spec.dist) if "default" in spec.names else ""
    clause = ", ".join(part for part in (default, f"{{ {', '.join(named)} }}" if named else "") if part)
    return f"import {clause} from \"{spec.dist}\";"


def _identifier(dist: str) -> str:
    """Turn a package name such as @shop/shop-money into an identifier such as shopMoney."""
    words = [word for word in dist.rpartition("/")[2].replace(".", "-").replace("_", "-").split("-") if word]
    return (words[0] + "".join(word.capitalize() for word in words[1:])) if words else "moved"


def _listed(names: tuple[str, ...]) -> str:
    """Join names as `a`, `b` and `c`."""
    quoted = [f"`{name}`" for name in names]
    return quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} and {quoted[-1]}"
