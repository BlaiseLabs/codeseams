"""Rewrite every import of a moved name so it points at the name's new module."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import libcst as cst
import libcst.metadata as md

from codeseams.moves.move_files import Blocker, Files, MoveError, PyFile, blocked, dotted, write_file
from codeseams.moves.move_guard import Moved
from codeseams.moves.move_paths import from_spelling, path_parts, relative_spelling, renamed, resolve
from codeseams.moves.move_text import joined_lines


@dataclass
class _Edits:
    """What one file needs, keyed by the ids of its original nodes."""

    imports: dict[int, Callable[[cst.CSTNode], cst.CSTNode | cst.RemovalSentinel]] = field(default_factory=dict)
    after: dict[int, list[str]] = field(default_factory=dict)
    expressions: dict[int, cst.BaseExpression] = field(default_factory=dict)

    def add_import_edit(self, node: cst.CSTNode, edit: Callable) -> None:
        """Queue a change to an import, after any change already queued for it."""
        earlier = self.imports.get(id(node))
        if earlier is None:
            self.imports[id(node)] = edit
            return

        def both(updated: cst.CSTNode) -> cst.CSTNode | cst.RemovalSentinel:
            first = earlier(updated)
            return first if isinstance(first, cst.RemovalSentinel) else edit(first)

        self.imports[id(node)] = both

    def add_after(self, statement: cst.CSTNode, text: str) -> None:
        """Queue a new statement right after an existing one, once."""
        queued = self.after.setdefault(id(statement), [])
        if text not in queued:
            queued.append(text)

    def empty(self) -> bool:
        """Say whether the file needs no change."""
        return not (self.imports or self.after or self.expressions)


def rewrite_importers(parsed: Files, files: list[str], moved: list[Moved]) -> list[str]:
    """Rewrite imports of moved names in the given files and return the files that changed."""
    changed = []
    for path in files:
        file = parsed.get(path)
        edits = _Edits()
        _plan_edits(file, moved, edits)
        if edits.empty():
            continue
        module = file.wrapper.visit(_Apply(edits))
        if module.code != file.module.code:
            write_file(parsed.root, path, module)
            parsed.forget(path)
            changed.append(path)
    return changed


def importer_blockers(parsed: Files, files: list[str], moved: list[Moved]) -> list[Blocker]:
    """Return every import in *files* the rewrite could not point at the new module, changing nothing."""
    found: list[Blocker] = []
    for path in files:
        _plan_edits(parsed.get(path), moved, _Edits(), found)
    return found


def _stop(file: PyFile, node: cst.CSTNode, problem: str, change: str) -> MoveError:
    """Return the error for one import the rewrite cannot follow, at the node's line."""
    line = file.line(node)
    return blocked([Blocker(file.path, line, f"{file.path} line {line} {problem}", change)])


def _cannot_share(file: PyFile, node: cst.CSTNode, item: Moved) -> MoveError:
    """Return the error for an import whose spelling cannot reach the new file."""
    return _stop(file, node, f"imports {item.source} by a name the new file {item.target} cannot share.",
                 f"Keep the definitions it imports from {item.source} in a module next to that file. Definitions "
                 "from separate top-level folders go in separate modules.")


def _plan_edits(file: PyFile, moved: list[Moved], edits: _Edits, found: list[Blocker] | None = None) -> None:
    """Find every import of a moved file in one file and decide its rewrite.

    With *found*, each import the rewrite cannot follow is added there and the search goes on.
    """
    for node in file.import_nodes:
        for item in moved:
            try:
                _plan_node(file, node, item, edits)
            except MoveError as error:
                if found is None:
                    raise
                found.extend(blocker for blocker in error.blockers if blocker not in found)


def _plan_node(file: PyFile, node: cst.Import | cst.ImportFrom, item: Moved, edits: _Edits) -> None:
    """Decide the rewrite of one import statement for one moved file."""
    if isinstance(node, cst.ImportFrom):
        _plan_from(file, node, item, edits)
    else:
        _plan_import(file, node, item, edits)


def _plan_from(file: PyFile, node: cst.ImportFrom, item: Moved, edits: _Edits) -> None:
    """Handle from-imports of the moved file itself and of the module object from its package."""
    base = resolve(file.path, dotted(node.module) or None, len(node.relative))
    if isinstance(node.names, cst.ImportStar):
        if base in item.source_names:
            _plan_star(file, node, item, edits)
        return
    if base in item.source_names:
        _plan_names(file, node, item, edits)
    for alias in node.names:
        full = f"{base}.{dotted(alias.name)}" if base else dotted(alias.name)
        if full in item.source_names:
            _plan_module_object(file, node, alias, item, edits)


def _plan_names(file: PyFile, node: cst.ImportFrom, item: Moved, edits: _Edits) -> None:
    """Point the moved names of `from old import a, b` at the new module."""
    moving = [alias for alias in node.names if dotted(alias.name) in item.names]
    if not moving:
        return
    if file.path == item.target:
        _drop_self_imports(file, node, moving, edits)
        return
    spelling = _from_target(file, node, item)
    if len(moving) == len(node.names):
        level, module = _split_spelling(spelling)
        edits.add_import_edit(node, lambda updated: _with_module(updated, level, module))
        return
    keep = {dotted(alias.name) for alias in node.names} - set(item.names)
    edits.add_import_edit(node, lambda updated: _keep_aliases(updated, keep))
    texts = [cst.Module([]).code_for_node(alias.with_changes(comma=cst.MaybeSentinel.DEFAULT)) for alias in moving]
    edits.add_after(file.parents[node], f"from {spelling} import {', '.join(texts)}")


def _drop_self_imports(file: PyFile, node: cst.ImportFrom, moving: list[cst.ImportAlias], edits: _Edits) -> None:
    """Remove imports of names that now live in this very file."""
    for alias in moving:
        if alias.asname is not None and dotted(alias.asname.name) != dotted(alias.name):
            raise _stop(file, node, f"imports {dotted(alias.name)} under another name, and that name now lives in "
                        "the same file.", f"Import {dotted(alias.name)} by its own name there, or put it in another "
                        "module.")
    keep = {dotted(alias.name) for alias in node.names} - {dotted(alias.name) for alias in moving}
    edits.add_import_edit(node, lambda updated: _keep_aliases(updated, keep))


def _from_target(file: PyFile, node: cst.ImportFrom, item: Moved) -> str:
    """Spell the new module for a from-import, keeping it relative when it was relative."""
    if node.relative:
        level, module = relative_spelling(file.path, ".".join(path_parts(item.target)))
        return from_spelling(level, module)
    spelling = renamed(dotted(node.module), item.source, item.target)
    if spelling is None:
        raise _cannot_share(file, node, item)
    return spelling


def _split_spelling(spelling: str) -> tuple[int, str]:
    """Split ..pkg.mod into its level and module."""
    module = spelling.lstrip(".")
    return len(spelling) - len(module), module


def _plan_star(file: PyFile, node: cst.ImportFrom, item: Moved, edits: _Edits) -> None:
    """After `from old import *`, import the moved names the file reads, since the star no longer brings them."""
    if file.path == item.target:
        return
    used = sorted({access.node.value for access in _unbound(file) if access.node.value in item.names})
    if used:
        edits.add_after(file.parents[node], f"from {_from_target(file, node, item)} import {', '.join(used)}")


def _unbound(file: PyFile) -> list[md.Access]:
    """Return reads of plain names that nothing in the file binds."""
    result = []
    for scope in {id(scope): scope for scope in file.scopes.values() if scope is not None}.values():
        result.extend(access for access in scope.accesses
                      if isinstance(access.node, cst.Name) and not list(access.referents))
    return result


def _plan_import(file: PyFile, node: cst.Import, item: Moved, edits: _Edits) -> None:
    """Handle `import pkg.old` and `import pkg.old as m`."""
    for alias in node.names:
        if dotted(alias.name) in item.source_names:
            _plan_module_object(file, node, alias, item, edits)


def _plan_module_object(
    file: PyFile, node: cst.Import | cst.ImportFrom, alias: cst.ImportAlias, item: Moved, edits: _Edits,
) -> None:
    """Rewrite `m.name` reads of a moved name through a module object to the new module's object."""
    local = dotted(alias.asname.name) if alias.asname else dotted(alias.name)
    references = _references(file, node, local)
    moving = [access for access in references if _moved_attribute(file, access, item)]
    if not moving:
        return
    if file.path == item.target:
        for access in moving:
            parent = file.parents[access]
            _check_not_shadowed(file, parent)
            edits.expressions[id(parent)] = cst.Name(parent.attr.value)
    else:
        statement, expression = _new_module_binding(file, node, alias, item)
        for access in moving:
            edits.expressions[id(access)] = expression
        edits.add_after(file.parents[node], statement)
    if len(moving) == len(references):
        edits.add_import_edit(node, lambda updated: _keep_aliases(
            updated, {_alias_key(other) for other in updated.names} - {_alias_key(alias)}))


def _check_not_shadowed(file: PyFile, attribute: cst.Attribute) -> None:
    """Stop when m.name would become name where a local of the same name hides the module-level one."""
    name = attribute.attr.value
    scope = file.scopes.get(attribute)
    if scope is None or isinstance(scope, md.GlobalScope):
        return
    if any(not isinstance(assignment.scope, md.GlobalScope) for assignment in scope.assignments[name]):
        raise _stop(file, attribute, f"reads {dotted(attribute)}, and {name} is also a local name there, so the "
                    "moved code cannot call it by its plain name.", f"Rename the local {name} in that function.")


def _references(file: PyFile, node: cst.CSTNode, local: str) -> list[cst.CSTNode]:
    """Return the nodes that read the name one import binds."""
    scope = file.scopes[node]
    result = []
    for assignment in scope.assignments[local]:
        if isinstance(assignment, md.ImportAssignment) and assignment.node is node:
            result.extend(access.node for access in assignment.references)
    return result


def _moved_attribute(file: PyFile, access: cst.CSTNode, item: Moved) -> bool:
    """Say whether a read is the head of `m.name` for a moved name."""
    parent = file.parents.get(access)
    return isinstance(parent, cst.Attribute) and parent.value is access and parent.attr.value in item.names


def _new_module_binding(
    file: PyFile, node: cst.Import | cst.ImportFrom, alias: cst.ImportAlias, item: Moved,
) -> tuple[str, cst.BaseExpression]:
    """Return the import statement and expression that reach the new module from this file."""
    stem = path_parts(item.target)[-1]
    if isinstance(node, cst.Import) and alias.asname is None:
        spelling = renamed(dotted(alias.name), item.source, item.target)
        if spelling is None:
            raise _cannot_share(file, node, item)
        return f"import {spelling}", cst.parse_expression(spelling)
    _check_free(file, node, stem)
    if isinstance(node, cst.Import):
        spelling = renamed(dotted(alias.name), item.source, item.target)
        if spelling is None:
            raise _cannot_share(file, node, item)
        return f"import {spelling} as {stem}" if spelling != stem else f"import {stem}", cst.Name(stem)
    return f"from {_package_spelling(file, node, alias, item)} import {stem}", cst.Name(stem)


def _check_free(file: PyFile, node: cst.CSTNode, name: str) -> None:
    """Stop when the name a new module import would bind is already taken where the import sits."""
    scope = file.scopes[node]
    if any(not _imports_module(assignment, name) for assignment in scope.assignments[name]):
        raise _stop(file, node, f"already uses the name {name}, so the new module cannot be imported under it.",
                    f"Give the module another name, or rename the {name} in {file.path}.")


def _imports_module(assignment: md.BaseAssignment, name: str) -> bool:
    """Say whether an existing binding is itself an import that binds the name."""
    return isinstance(assignment, md.ImportAssignment) and assignment.name == name


def _package_spelling(file: PyFile, node: cst.ImportFrom, alias: cst.ImportAlias, item: Moved) -> str:
    """Spell the package of the new module for `from package import module`."""
    target = path_parts(item.target)
    if node.relative:
        level, module = relative_spelling(file.path, ".".join(target[:-1]))
        return from_spelling(level, module)
    full = f"{dotted(node.module)}.{dotted(alias.name)}" if node.module else dotted(alias.name)
    spelling = renamed(full, item.source, item.target)
    if spelling is None or "." not in spelling:
        raise _cannot_share(file, node, item)
    return spelling.rpartition(".")[0]


def _alias_key(alias: cst.ImportAlias) -> tuple[str, str]:
    """Identify an alias by its name and local name."""
    return dotted(alias.name), dotted(alias.asname.name) if alias.asname else ""


def _with_module(node: cst.ImportFrom, level: int, module: str) -> cst.ImportFrom:
    """Point a from-import at another module, keeping its names and their formatting."""
    return node.with_changes(module=cst.parse_expression(module) if module else None,
                             relative=[cst.Dot() for _ in range(level)])


def _keep_aliases(node: cst.CSTNode, keep: set) -> cst.CSTNode | cst.RemovalSentinel:
    """Keep only some aliases of an import, by name or by (name, local name), fixing the last comma."""
    names = list(node.names)
    kept = [alias for alias in names if dotted(alias.name) in keep or _alias_key(alias) in keep]
    if not kept:
        return cst.RemoveFromParent()
    if kept[-1] is not names[-1]:
        kept[-1] = kept[-1].with_changes(comma=names[-1].comma)
    return node.with_changes(names=kept)


def keep_bindings(small: cst.BaseSmallStatement, drop: set[str]) -> cst.BaseSmallStatement | cst.RemovalSentinel:
    """Remove the aliases of an import whose bound names are in *drop*, leaving other statements alone."""
    if not isinstance(small, (cst.Import, cst.ImportFrom)) or isinstance(small.names, cst.ImportStar):
        return small
    keep = {_alias_key(alias) for alias in small.names if (_alias_key(alias)[1] or dotted(alias.name)) not in drop}
    return _keep_aliases(small, keep)


class _Apply(cst.CSTTransformer):
    """Apply planned edits by the identity of the original nodes."""

    def __init__(self, edits: _Edits) -> None:
        self.edits = edits
        self.removed: set[int] = set()

    def leave_Attribute(self, original_node: cst.Attribute, updated_node: cst.Attribute) -> cst.BaseExpression:
        return self.edits.expressions.get(id(original_node), updated_node)

    def leave_Name(self, original_node: cst.Name, updated_node: cst.Name) -> cst.BaseExpression:
        return self.edits.expressions.get(id(original_node), updated_node)

    def leave_Import(self, original_node: cst.Import, updated_node: cst.Import):
        edit = self.edits.imports.get(id(original_node))
        return updated_node if edit is None else edit(updated_node)

    def leave_ImportFrom(self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom):
        edit = self.edits.imports.get(id(original_node))
        return updated_node if edit is None else edit(updated_node)

    def leave_SimpleStatementLine(self, original_node: cst.SimpleStatementLine, updated_node: cst.SimpleStatementLine):
        extra = [cst.parse_statement(text) for text in self.edits.after.get(id(original_node), [])]
        if not updated_node.body:
            if not extra:
                return self._removed(updated_node)
            return cst.FlattenSentinel([extra[0].with_changes(leading_lines=updated_node.leading_lines), *extra[1:]])
        if extra:
            return cst.FlattenSentinel([updated_node, *extra])
        return updated_node

    def _removed(self, node: cst.SimpleStatementLine) -> cst.SimpleStatementLine:
        """Stand a pass in for a removed line, so its block can hand its comments on and never ends up empty."""
        marker = node.with_changes(body=[cst.Pass()])
        self.removed.add(id(marker))
        return marker

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        return updated_node.with_changes(body=self._without_removed(updated_node.body, keep_one=False))

    def leave_IndentedBlock(self, original_node: cst.IndentedBlock, updated_node: cst.IndentedBlock):
        return updated_node.with_changes(body=self._without_removed(updated_node.body, keep_one=True))

    def _without_removed(self, body: Sequence[cst.BaseStatement], keep_one: bool) -> list[cst.BaseStatement]:
        """Drop removed lines, giving their leading lines to the next statement. A block keeps one pass if empty."""
        result: list[cst.BaseStatement] = []
        carried: list[cst.EmptyLine] = []
        for statement in body:
            if id(statement) in self.removed:
                carried.extend(statement.leading_lines)
                continue
            if carried:
                statement = statement.with_changes(leading_lines=joined_lines(carried, statement.leading_lines))
                carried = []
            result.append(statement)
        if not result and keep_one and body:
            return [body[0]]
        return result
