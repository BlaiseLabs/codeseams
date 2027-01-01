"""Build an editable module plan from the dependencies between Python, JavaScript and TypeScript definitions."""

from __future__ import annotations

import ast
from collections.abc import Callable
from dataclasses import dataclass
from heapq import heappop, heappush
from pathlib import Path
from typing import Any

from codeseams.model_rules.key_guard import scrub
from codeseams.models import Model
from codeseams.planning.plan_cycles import PlanError, untangle
from codeseams.planning.plan_names import label_groups, suggest_names, valid_label
from codeseams.planning.vague_names import vague_words
from codeseams.source_files import is_js, source_paths

__all__ = ["Definition", "PlanError", "build_plan", "definitions_in", "write_plan"]


@dataclass(frozen=True)
class Definition:
    """Describe one top-level Python, JavaScript or TypeScript definition that can be moved."""

    identifier: str
    name: str
    path: str
    lines: int
    uses: frozenset[str]


@dataclass(frozen=True)
class _Source:
    """Keep parsed module bindings while resolving dependency edges."""

    path: str
    tree: ast.Module
    nodes: tuple[tuple[str, ast.stmt], ...]


def build_plan(root: Path, settings: object, model: Model | None, seed: int = 0,
               before: Callable[[list[Any]], None] = lambda _: None) -> tuple[dict[str, Any], str]:
    """Return a deterministic plan and the one-line status for its model step.

    Membership comes from the graph alone. The groups are reshaped until they add no import cycle, so the plan
    passes the same check as seams apply. A vague module name gets a suggested_name, from one model call when a
    model is set, else from its purpose line. *before* hears the groups before any model is asked.
    """
    definitions = definitions_in(root, settings)
    limit = settings.get("max_module_lines")
    groups = untangle(_groups(definitions, limit), definitions, limit)
    before(groups)
    labels, label_status = label_groups(groups, model)
    modules = []
    # Groups are deliberately enumerated independently of model output.  A
    # short (or otherwise malformed) reply must never be able to lose code.
    for index, group in enumerate(groups, 1):
        label = labels[index - 1]
        default = f"unnamed_{index}"
        name, purpose = valid_label(label, default, {item["name"] for item in modules})
        modules.append({"name": name, "purpose": purpose, "members": [item.identifier for item in group]})
    suggestions = suggest_names(modules, vague_words(settings), model)
    for module in modules:
        if module["name"] in suggestions:
            module["suggested_name"] = suggestions[module["name"]]
    return {"version": 1, "seed": seed, "module": modules}, label_status


def definitions_in(root: Path, settings: object, skipped: dict[str, int] | None = None) -> list[Definition]:
    """Read top-level definitions in stable path and source order.

    Files that cannot be parsed are left out. When *skipped* is given, each one is recorded there with the
    line of its first error (0 when the file cannot be read at all). Node starts only when JS or TS files exist.
    """
    paths = source_paths(root, settings)
    python = _python_definitions(root, [path for path in paths if path.suffix == ".py"], skipped)
    scripts = [path for path in paths if is_js(path)]
    if not scripts:
        return python
    from codeseams.planning.plan_js import js_definitions

    found = python + js_definitions(root, scripts, skipped)
    return sorted(found, key=lambda item: tuple(item.path.split("/")))


def _python_definitions(root: Path, paths: list[Path], skipped: dict[str, int] | None) -> list[Definition]:
    """Read top-level Python definitions and resolve the definitions each one uses."""
    sources = _sources(root, paths, skipped)
    identifiers = _identifiers(sources)
    modules = _module_paths(sources)
    result = []
    for source in sources:
        imports = _imports(source.tree, source.path, modules, identifiers)
        local = _local_bindings(source.path, identifiers)
        for name, node in source.nodes:
            identifier = identifiers[(source.path, name, node.lineno)]
            uses = _uses(node, identifier, local, imports)
            result.append(Definition(
                identifier, name, source.path, node.end_lineno - node.lineno + 1, uses,
            ))
    return result


_LOADED_BY_PATH = frozenset({"setup.py", "conftest.py", "noxfile.py"})
_JS_LOADED_BY_PATH = frozenset({"gulpfile", "gruntfile"})
_MIGRATION_FOLDERS = frozenset({"alembic", "migrations"})


def loaded_by_path(relative: str) -> bool:
    """Say whether a tool runs this file by its path, as with setup.py, conftest.py, docs/conf.py and migrations.

    In JS and TS these are config files such as `vite.config.ts` and `.eslintrc.js`, and gulp and Grunt files.
    Moving a definition out of such a file, or adding a new file beside it, changes what the tool runs.
    """
    parts = relative.split("/")
    if parts[-1] in _LOADED_BY_PATH or _MIGRATION_FOLDERS & set(parts[:-1]):
        return True
    if is_js(relative):
        name = parts[-1].lower()
        return name.startswith(".") or ".config." in name or name.partition(".")[0] in _JS_LOADED_BY_PATH
    return parts[-1] == "conf.py" and len(parts) > 1 and parts[-2] in ("doc", "docs")


def _sources(root: Path, paths: list[Path], skipped: dict[str, int] | None = None) -> list[_Source]:
    """Parse each source file once and retain its top-level movable nodes. Files tools load by path stay out."""
    result = []
    for path in paths:
        relative = path.relative_to(root).as_posix()
        if loaded_by_path(relative):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, SyntaxError, UnicodeDecodeError) as error:
            if skipped is not None:
                skipped[relative] = getattr(error, "lineno", None) or 0
            continue
        result.append(_Source(relative, tree, tuple(_nodes(tree))))
    return result


def _identifiers(sources: list[_Source]) -> dict[tuple[str, str, int], str]:
    """Give each source binding a stable identifier before finding its edges."""
    result = {}
    for source in sources:
        totals = {name: sum(other == name for other, _ in source.nodes) for name, _ in source.nodes}
        for name, node in source.nodes:
            suffix = f"@{node.lineno}" if totals[name] > 1 else ""
            result[(source.path, name, node.lineno)] = f"{source.path}::{name}{suffix}"
    return result


def _local_bindings(path: str, identifiers: dict[tuple[str, str, int], str]) -> dict[str, set[str]]:
    """Map names to definitions in this file, never similarly named other files."""
    result: dict[str, set[str]] = {}
    for (candidate, name, _), identifier in identifiers.items():
        if candidate == path:
            result.setdefault(name, set()).add(identifier)
    return result


def _uses(
    node: ast.stmt, own_identifier: str, local: dict[str, set[str]], imports: dict[str, set[str]],
) -> frozenset[str]:
    """Resolve local and explicitly imported uses to concrete definition ids."""
    result = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
            targets = imports.get(child.id, local.get(child.id, set()))
            result.update(target for target in targets if target != own_identifier)
        elif isinstance(child, ast.Attribute) and isinstance(child.ctx, ast.Load):
            result.update(imports.get(_attribute_name(child), set()))
    return frozenset(result)


def _attribute_name(node: ast.Attribute) -> str:
    """Return a dotted attribute chain, or an empty string for dynamic access."""
    parts = [node.attr]
    value = node.value
    while isinstance(value, ast.Attribute):
        parts.append(value.attr)
        value = value.value
    if isinstance(value, ast.Name):
        parts.append(value.id)
        return ".".join(reversed(parts))
    return ""


def _imports(
    tree: ast.Module, path: str, modules: dict[str, str],
    identifiers: dict[tuple[str, str, int], str],
) -> dict[str, set[str]]:
    """Resolve explicit imports to local definition ids when their module is scanned."""
    result: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            result.update(_from_imports(node, path, modules, identifiers))
        elif isinstance(node, ast.Import):
            result.update(_module_imports(node, modules, identifiers))
    return result


def _from_imports(
    node: ast.ImportFrom, path: str, modules: dict[str, str],
    identifiers: dict[tuple[str, str, int], str],
) -> dict[str, set[str]]:
    """Resolve names imported directly from one scanned module."""
    target_module = _import_module(path, node.module, node.level)
    target_path = modules.get(target_module)
    bindings = {} if target_path is None else _local_bindings(target_path, identifiers)
    result = {}
    for alias in node.names:
        if alias.name == "*":
            continue
        local_name = alias.asname or alias.name
        direct = bindings.get(alias.name)
        if direct is not None:
            result[local_name] = direct
            continue
        child_path = modules.get(f"{target_module}.{alias.name}")
        if child_path is not None:
            for name, values in _local_bindings(child_path, identifiers).items():
                result[f"{local_name}.{name}"] = values
    return result


def _module_imports(
    node: ast.Import, modules: dict[str, str], identifiers: dict[tuple[str, str, int], str],
) -> dict[str, set[str]]:
    """Resolve attributes of a scanned module imported under a local name."""
    result = {}
    for alias in node.names:
        target_path = modules.get(alias.name)
        if target_path is not None:
            binding = alias.asname or alias.name
            for name, values in _local_bindings(target_path, identifiers).items():
                result[f"{binding}.{name}"] = values
    return result


def _module_paths(sources: list[_Source]) -> dict[str, str]:
    """Return module names relative to every conventional local import root."""
    paths = {source.path for source in sources}
    roots = _import_roots(paths)
    result = {}
    for path in sorted(paths):
        parts = path.removesuffix(".py").split("/")
        if parts[-1] == "__init__":
            parts.pop()
        for root in roots:
            if parts[:len(root)] == root:
                name = ".".join(parts[len(root):])
                if name:
                    result.setdefault(name, path)
    return result


def _import_roots(paths: set[str]) -> list[list[str]]:
    """Find scan, src, and directories immediately above Python packages."""
    roots: set[tuple[str, ...]] = {()}
    if any(path.startswith("src/") for path in paths):
        roots.add(("src",))
    for path in paths:
        parts = path.split("/")
        if parts[-1] == "__init__.py":
            roots.add(tuple(parts[:-2]))
    return [list(root) for root in sorted(roots, key=lambda item: (len(item), item))]


def _import_module(path: str, module: str | None, level: int) -> str:
    """Turn an import-from's relative spelling into a dotted local module name."""
    package = path.removesuffix(".py").split("/")[:-1]
    if not level:
        return "" if module is None else module
    package = package[:len(package) - level + 1]
    parts = package + ([] if module is None else module.split("."))
    return ".".join(parts)


def _nodes(tree: ast.Module) -> list[tuple[str, ast.stmt]]:
    """Find functions, classes, and names bound by module-level assignments."""
    result: list[tuple[str, ast.stmt]] = []
    imported = _imported_names(tree)

    def visit(node: ast.AST) -> None:
        """Visit a node while stopping at lexical scopes."""
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            result.append((node.name, node))
            return
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and not _is_reexport(node, imported):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            result.extend((name, node) for target in targets for name in _bound_names(target))
        # Definitions in module-level if/try/with blocks bind at module scope.
        # Recursing through all their AST containers also reaches except and
        # match-case bodies, while the early return above excludes locals.
        for child in ast.iter_child_nodes(node):
            visit(child)

    for statement in tree.body:
        visit(statement)
    return result


def _imported_names(tree: ast.Module) -> set[str]:
    """Return bindings introduced by imports, which are not movable definitions."""
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            names.update(alias.asname or alias.name.partition(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.update(alias.asname or alias.name for alias in node.names if alias.name != "*")
    return names


def _is_reexport(node: ast.Assign | ast.AnnAssign, imported: set[str]) -> bool:
    """Leave aliases of imported objects out of a plan."""
    value = node.value
    if isinstance(value, ast.Name):
        return value.id in imported
    return isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name) and value.value.id in imported


def _bound_names(node: ast.AST) -> list[str]:
    """Return simple and unpacked names introduced by one assignment target."""
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, (ast.Tuple, ast.List)):
        return [name for element in node.elts for name in _bound_names(element)]
    return []


def _groups(definitions: list[Definition], limit: int) -> list[list[Definition]]:
    """Find undirected dependency communities then split them by the line budget."""
    by_identifier: dict[str, int] = {}
    for index, item in enumerate(definitions):
        by_identifier[item.identifier] = index
    neighbours = [set() for _ in definitions]
    for index, item in enumerate(definitions):
        for identifier in item.uses:
            other = by_identifier.get(identifier)
            if other is not None and other != index:
                neighbours[index].add(other)
                neighbours[other].add(index)
    communities = _communities(neighbours)
    return [group for community in communities for group in _split(community, definitions, limit)]


def _communities(neighbours: list[set[int]]) -> list[list[int]]:
    """Greedily merge graph communities when that raises modularity, the biggest gain first.

    A merge changes only the gains of the merged community, so only those are worked out again. A community keeps the
    number of its first definition, and of equal gains the lowest numbers win.
    """
    edges = sum(map(len, neighbours)) // 2
    members = {index: [index] for index in range(len(neighbours))}
    links = {index: dict.fromkeys(others, 1) for index, others in enumerate(neighbours)}
    degrees = [len(others) for others in neighbours]
    waiting: list[tuple[int, int, int]] = []

    def offer(one: int, other: int) -> None:
        """Queue a merge of two linked communities when it would raise modularity."""
        gain = _gain(links, degrees, edges, one, other)
        if gain > 0:
            heappush(waiting, (-gain, min(one, other), max(one, other)))

    for one, others in links.items():
        for other in others:
            if one < other:
                offer(one, other)
    while waiting:
        lost, first, second = heappop(waiting)
        if first not in members or second not in members or -lost != _gain(links, degrees, edges, first, second):
            continue  # one of the two has merged since this was queued
        members[first] += members.pop(second)
        degrees[first] += degrees[second]
        _relink(links, first, second)
        for other in links[first]:
            offer(first, other)
    return [sorted(community) for community in members.values()]


def _gain(links: dict[int, dict[int, int]], degrees: list[int], edges: int, one: int, other: int) -> int:
    """Return how much merging two communities would raise modularity, scaled to a whole number."""
    return 2 * links[one].get(other, 0) * edges - degrees[one] * degrees[other]


def _relink(links: dict[int, dict[int, int]], first: int, second: int) -> None:
    """Give the first community every link the second one had."""
    for other, count in links.pop(second).items():
        del links[other][second]
        if other != first:
            links[first][other] = links[other][first] = links[first].get(other, 0) + count


def _split(component: list[int], definitions: list[Definition], limit: int) -> list[list[Definition]]:
    """Keep each community chunk within the configured physical-line budget.

    One definition longer than the budget cannot be cut by moving code, so it gets a module of its own.
    """
    groups, current, lines = [], [], 0
    for index in component:
        item = definitions[index]
        if item.lines > limit:
            groups.append([item])
            continue
        if current and lines + item.lines > limit:
            groups.append(current)
            current, lines = [], 0
        current.append(item)
        lines += item.lines
    if current:
        groups.append(current)
    return groups


def write_plan(path: Path, plan: dict[str, Any]) -> None:
    """Write the documented TOML representation of a plan."""
    lines = [
        "# version is the plan format. seed makes this generated grouping repeatable.",
        "# Each module has a name, one-sentence purpose, and members to move into it.",
        "# Move a definition by moving its path::name member to another module table.",
        f"version = {plan['version']}",
        f"seed = {plan['seed']}",
    ]
    for module in plan["module"]:
        lines.extend(["", "[[module]]", f'name = {_quote(module["name"])}', f'purpose = {_quote(module["purpose"])}'])
        members = ", ".join(_quote(member) for member in module["members"])
        lines.append(f"members = [{members}]")
    path.write_text(scrub("\n".join(lines)) + "\n", encoding="utf-8")


def _quote(value: str) -> str:
    """Return a TOML basic string without bringing in a TOML writer."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
