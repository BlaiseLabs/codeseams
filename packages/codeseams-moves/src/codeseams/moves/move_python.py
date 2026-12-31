"""Move one plan module's Python definitions into its file with LibCST, keeping comments and formatting."""

from __future__ import annotations

import posixpath
from dataclasses import dataclass
from pathlib import Path

import libcst as cst

from codeseams.moves.entry_points import entry_point_blockers, rewrite_published
from codeseams.moves.move_files import (
    Binding,
    Blocker,
    Files,
    PyFile,
    Use,
    blocked,
    bound_names,
    descendants,
    guarded_imports,
    import_bindings,
    uses,
    write_file,
)
from codeseams.moves.move_guard import Moved, candidates, moved_from, reference_blockers
from codeseams.moves.move_lazy import with_lazy_names
from codeseams.moves.move_paths import canonical_name, from_spelling, relative_spelling, resolve
from codeseams.moves.move_rewrite import importer_blockers, keep_bindings, rewrite_importers
from codeseams.moves.move_text import insert_imports, is_import, joined_lines, statement_text

_MODULE_ONLY = frozenset({"__name__", "__file__", "__spec__", "__package__", "__loader__", "__path__",
                          "__cached__", "__builtins__", "__doc__", "globals"})
_FOLDER_ONLY = frozenset({"__file__", "__package__"})


@dataclass(frozen=True)
class Move:
    """One plan module: the definitions that leave their files for the module's file."""

    module: str
    purpose: str
    target: str
    sources: tuple[tuple[str, tuple[str, ...]], ...]

    @property
    def count(self) -> int:
        """Return how many names move."""
        return sum(len(names) for _, names in self.sources)


@dataclass(frozen=True)
class _Need:
    """One import the moved code needs in its new file."""

    name: str
    key: tuple[str, ...]
    statement: str


@dataclass
class _Taken:
    """What one source file gives up: statement texts, the imports they need and their future flags."""

    texts: list[str]
    needs: dict[str, _Need]
    stars: list[str]
    future: tuple[str, ...]
    newline: str


def move(root: Path, files: list[str], plan_move: Move, checked: frozenset[str] = frozenset(),
         move_published: bool = False) -> list[str]:
    """Carry out one module's moves in *root* and return every file it looked at or changed, sorted.

    *checked* lists files whose imports by a runtime name the developer has read and trusts.
    """
    moved = [moved_from(root, source, names, plan_move.target) for source, names in plan_move.sources]
    if not moved:
        return []
    parsed = Files(root)
    scanned = candidates(root, files, moved)
    found = move_blockers(parsed, scanned, moved, plan_move, checked, move_published)
    if found:
        raise blocked(found, f"Cannot move module {plan_move.module}. ")
    local = {name for item in moved for name in item.names}
    taken = [_take(parsed, item, moved, local, scanned, plan_move) for item in moved]
    _build_target(parsed, plan_move, taken, moved)
    everything = sorted({*scanned, plan_move.target, *(item.source for item in moved)})
    rewrite_importers(parsed, everything, moved)
    if move_published and rewrite_published(root, moved):
        everything.append("pyproject.toml")
    return everything


def move_blockers(
    parsed: Files, scanned: list[str], moved: list[Moved], plan_move: Move, checked: frozenset[str] = frozenset(),
    move_published: bool = False,
) -> list[Blocker]:
    """Return every blocker this module's move would meet, found before any file changes.

    Importers are checked only when the move leaves them as they are, which is every file but the sources and the
    module's own file, so the answer is the same one the rewrite would give.
    """
    found = [*_name_blockers(plan_move), *_target_path_blockers(parsed.root, plan_move)]
    found.extend(reference_blockers(parsed, scanned, moved, checked))
    local = {name for item in moved for name in item.names}
    for item in moved:
        found.extend(_source_blockers(parsed.get(item.source), item, moved, local, plan_move.target))
    touched = {item.source for item in moved} | {plan_move.target}
    found.extend(importer_blockers(parsed, [path for path in scanned if path not in touched], moved))
    found.extend(entry_point_blockers(parsed.root, moved, move_published))
    return found


def _name_blockers(plan_move: Move) -> list[Blocker]:
    """List dunder names and two definitions with one name, which cannot share one file."""
    seen: dict[str, str] = {}
    found = []
    for source, names in plan_move.sources:
        for name in names:
            if name.startswith("__") and name.endswith("__"):
                found.append(Blocker(source, 0, f"{name} in {source} describes its own file, so it stays there.",
                                     "Put it in the module whose file is that file."))
            elif name in seen:
                found.append(Blocker(source, 0, f"{name} is defined in {seen[name]} and in {source}, and one file "
                                     "cannot hold both.", f"Put one {name} in another module, or rename one."))
            seen.setdefault(name, source)
    return found


def _target_path_blockers(root: Path, plan_move: Move) -> list[Blocker]:
    """List a module file that would clash with a package folder of the same name."""
    folder = root / plan_move.target.removesuffix(".py")
    if not folder.is_dir():
        return []
    return [Blocker(plan_move.target, 0, f"{plan_move.target} would sit next to the folder "
                    f"{folder.relative_to(root).as_posix()} with the same name.", "Give the module another name.")]


def _source_blockers(file: PyFile, item: Moved, moved: list[Moved], local: set[str], target: str) -> list[Blocker]:
    """List what stops the moved definitions of one source file from leaving it."""
    chosen, found = _chosen(file, item)
    statements = [file.module.body[index] for index in chosen]
    inside = descendants(statements)
    found.extend(_rebinding_blockers(file, item, inside))
    found.extend(_global_blockers(file, statements, local))
    found.extend(_read_blockers(file, local, inside, target))
    return found


def _at(file: PyFile, node: cst.CSTNode, problem: str, change: str) -> Blocker:
    """Return a blocker at a node's line, with the problem spelled from the file and line."""
    line = file.line(node)
    return Blocker(file.path, line, f"{file.path} line {line} {problem}", change)


def _take(
    parsed: Files, item: Moved, moved: list[Moved], local: set[str], scanned: list[str], plan_move: Move,
) -> _Taken:
    """Cut the moved statements out of one source file, rewrite it and return what they need."""
    root = parsed.root
    file = parsed.get(item.source)
    chosen, _ = _chosen(file, item)
    inside = descendants([file.module.body[index] for index in chosen])
    needs, stars, renamed = _needs(root, file, moved, local, inside, plan_move.target)
    texts = [_renamed_text(file.module, file.module.body[index], renamed) for index in chosen]
    shared = _imported_elsewhere(parsed, scanned, item)
    write_file(root, item.source, _edited_source(root, file, item, chosen, inside, shared))
    parsed.forget(item.source)
    return _Taken(texts, needs, stars, _future(file.module), file.module.default_newline)


def _chosen(file: PyFile, item: Moved) -> tuple[list[int], list[Blocker]]:
    """Return the indexes of the top-level statements that define the moved names, and what stops the rest."""
    wanted, found, chosen, blockers = set(item.names), set(), [], []
    for index, statement in enumerate(file.module.body):
        names = bound_names(statement)
        hits = [name for name in names if name in wanted]
        if not hits:
            continue
        found.update(hits)
        rest = [name for name in names if name not in wanted]
        if rest:
            blockers.append(_at(file, statement, f"binds {hits[0]} and {rest[0]} in one statement, but the plan puts "
                                "them in different modules.", f"Put {hits[0]} and {rest[0]} in the same module."))
            continue
        chosen.append(index)
    blockers.extend(Blocker(file.path, _binding_line(file, name), f"{file.path} has no plain top-level definition "
                            f"of {name}. A definition inside an if, try or with block cannot move.",
                            f"Keep {name} in a module whose file is {file.path}.")
                    for name in sorted(wanted - found))
    return chosen, blockers


def _binding_line(file: PyFile, name: str) -> int:
    """Return the first line that binds a module-level name, or 0 when none does."""
    lines = [file.line(assignment.node) for assignment in file.scopes[file.module].assignments[name]
             if getattr(assignment, "node", None) is not None]
    return min(lines, default=0)


def _global_blockers(file: PyFile, statements: list[cst.CSTNode], local: set[str]) -> list[Blocker]:
    """List moved code that declares global a name that stays, since it would then set the new module's name."""
    found: list[tuple[cst.Global, str]] = []

    class _Globals(cst.CSTVisitor):
        def visit_Global(self, node: cst.Global) -> None:
            found.extend((node, item.name.value) for item in node.names if item.name.value not in local)

    for statement in statements:
        statement.visit(_Globals())
    return [_at(file, node, f"declares {name} global, and {name} stays in the old file, so after the move the code "
                "would set a different name.", f"Put {name} in the same module as the code that declares it global.")
            for node, name in found]


def _rebinding_blockers(file: PyFile, item: Moved, inside: set[int]) -> list[Blocker]:
    """List code that stays behind and binds a moved name, since that binding would no longer reach it."""
    scope = file.scopes[file.module]
    found = []
    for name in item.names:
        for assignment in scope.assignments[name]:
            node = getattr(assignment, "node", None)
            if node is not None and id(node) not in inside:
                found.append(_at(file, node, f"binds {name} outside its definition, so the name cannot move "
                                 "without changing what that line does.",
                                 f"Put {name} in the same module as the code at that line."))
    return found


@dataclass(frozen=True)
class _Reads:
    """What one source file offers the names its moved code reads."""

    file: PyFile
    bindings: dict[str, Binding]
    guarded: set[str]
    stars: list[str]
    local: set[str]
    target: str


def _reads(file: PyFile, local: set[str], target: str) -> _Reads:
    """Gather the facts about a source file that the reads of its moved code are checked against."""
    return _Reads(file, import_bindings(file.module), set(guarded_imports(file.module)), _star_lines(file), local,
                  target)


def _read_blockers(file: PyFile, local: set[str], inside: set[int], target: str) -> list[Blocker]:
    """List reads in the moved code that would mean something else, or come from nowhere, in the new file.

    Each name is listed once per file, at its first read, since one change fixes them all.
    """
    reads = _reads(file, local, target)
    found: dict[str, Blocker] = {}
    for use in uses(file, inside):
        blocker = None if use.name in found else _read_blocker(reads, use)
        if blocker is not None:
            found[use.name] = blocker
    return list(found.values())


def _read_blocker(reads: _Reads, use: Use) -> Blocker | None:
    """Return what stops one read from working in the new file, or None when it will."""
    file, name = reads.file, use.name
    keep = f"keep the code that reads it in a module whose file is {file.path}."
    if name in _MODULE_ONLY:
        if _same_in_folder(name, file.path, reads.target):
            return None
        return _at(file, use.node, f"reads {name}, which would mean the new module after the move.", f"K{keep[1:]}")
    if use.kind == "unknown":
        if name in reads.local or isinstance(use.node, cst.SimpleString) or reads.stars:
            return None
        return _at(file, use.node, f"reads {name}, which nothing in the file defines, so the mover cannot tell "
                   "where it comes from.", f"Import {name} at the top of {file.path}, or {keep}")
    if use.kind == "builtin" or (name in reads.local and not use.from_import):
        return None
    if (reads.bindings.get(name) if use.from_import else None) is None and name in reads.guarded:
        return _at(file, use.node, f"reads {name}, which an import inside an if, try or with block binds, so the "
                   "mover cannot tell which import the new module needs.",
                   f"Import {name} once at the top level of {file.path}, or {keep}")
    return None


def _needs(
    root: Path, file: PyFile, moved: list[Moved], local: set[str], inside: set[int], target: str,
) -> tuple[dict[str, _Need], list[str], dict[int, str]]:
    """Work out the imports the moved code needs, and the star imports it may lean on."""
    reads = _reads(file, local, target)
    bindings = reads.bindings
    needs: dict[str, _Need] = {}
    stars: list[str] = []
    renamed: dict[int, str] = {}
    for use in uses(file, inside):
        blocker = _read_blocker(reads, use)
        if blocker is not None:
            raise blocked([blocker])
        if use.name in _MODULE_ONLY:
            continue
        if use.kind == "unknown":
            if use.name not in local and not isinstance(use.node, cst.SimpleString):
                stars = reads.stars
            continue
        need = _need_for(root, file, use, bindings, moved, local, target)
        _rename_local_alias(file.path, use, bindings, moved, renamed)
        if need is not None:
            needs[use.name] = need
    return needs, stars, renamed


def _same_in_folder(name: str, path: str, target: str) -> bool:
    """Say whether a module-only name keeps its meaning because the target sits in the same folder."""
    return name in _FOLDER_ONLY and posixpath.dirname(path) == posixpath.dirname(target)


def _rename_local_alias(
    path: str, use: Use, bindings: dict[str, Binding], moved: list[Moved], renamed: dict[int, str],
) -> None:
    """Record an aliased moved import so its selected read can use the name now local to the target."""
    binding = bindings.get(use.name) if use.from_import else None
    if binding is not None and _binds_moved(path, binding, moved) and binding.asname:
        renamed[id(use.node)] = binding.imported


def _need_for(
    root: Path, file: PyFile, use: Use, bindings: dict[str, Binding], moved: list[Moved], local: set[str],
    target: str,
) -> _Need | None:
    """Return the import one read needs in the new file, or None when it needs none."""
    if use.kind == "builtin" or (use.name in local and not use.from_import):
        return None
    binding = bindings.get(use.name) if use.from_import else None
    if binding is None:
        return _from_source(root, file.path, use.name)
    if _binds_moved(file.path, binding, moved):
        return None
    return _import_need(root, file.path, binding, target)


def _star_lines(file: PyFile) -> list[str]:
    """Return the file's star import statements, which may define a name nothing else in it binds."""
    return [statement_text(file.module, statement).strip() for statement in file.module.body
            if isinstance(statement, cst.SimpleStatementLine)
            and any(isinstance(small, cst.ImportFrom) and isinstance(small.names, cst.ImportStar)
                    for small in statement.body)]


def _binds_moved(path: str, binding: Binding, moved: list[Moved]) -> bool:
    """Say whether an import brings in a name that moves into the same file, which then needs no import."""
    if binding.kind != "from":
        return False
    base = resolve(path, binding.module or None, binding.level)
    for item in moved:
        if base in item.source_names and binding.imported in item.names:
            return True
    return False


def _renamed_text(module: cst.Module, statement: cst.BaseStatement, renamed: dict[int, str]) -> str:
    """Return one moved statement after changing aliases whose imports now live beside their targets."""
    if not renamed:
        return statement_text(module, statement)

    class Rename(cst.CSTTransformer):
        """Replace only the resolved reads selected above, never a same-spelled local name."""

        def leave_Name(self, original_node: cst.Name, updated_node: cst.Name) -> cst.Name:
            name = renamed.get(id(original_node))
            return updated_node.with_changes(value=name) if name is not None else updated_node

    return statement_text(module, statement.visit(Rename()))


def _import_need(root: Path, path: str, binding: Binding, target: str) -> _Need:
    """Copy one import into the new file, keeping relative imports relative."""
    alias = f" as {binding.asname}" if binding.asname else ""
    if binding.kind == "import":
        return _Need(binding.name, ("import", binding.module, binding.name), f"import {binding.module}{alias}")
    if binding.level:
        absolute = resolve(path, binding.module or None, binding.level)
        spelling = from_spelling(*relative_spelling(target, absolute))
        module = _normal(root, absolute)
    else:
        spelling = module = binding.module
    return _Need(binding.name, ("from", module, binding.imported, binding.name),
                 f"from {spelling} import {binding.imported}{alias}")


def _from_source(root: Path, path: str, name: str) -> _Need:
    """Import a name that stays behind in the source file."""
    module = canonical_name(root, path)
    return _Need(name, ("from", module, name, name), f"from {module} import {name}")


def _normal(root: Path, dotted_name: str) -> str:
    """Turn a root-spelled module name into the name other code imports it by, when it is a file here."""
    base = dotted_name.replace(".", "/")
    for candidate in (f"{base}.py", f"{base}/__init__.py"):
        if (root / candidate).is_file():
            return canonical_name(root, candidate)
    return dotted_name


def binding_key(root: Path, path: str, binding: Binding) -> tuple[str, ...]:
    """Identify what an existing import binds, the same way needs are identified."""
    if binding.kind == "import":
        return ("import", binding.module, binding.name)
    module = _normal(root, resolve(path, binding.module or None, binding.level)) if binding.level else binding.module
    return ("from", module, binding.imported, binding.name)


def _future(module: cst.Module) -> tuple[str, ...]:
    """Return the sorted __future__ features a file turns on."""
    names = set()
    for binding in import_bindings(module).values():
        if binding.kind == "from" and binding.module == "__future__":
            names.add(binding.imported)
    return tuple(sorted(names))


def _imported_elsewhere(parsed: Files, files: list[str], item: Moved) -> set[str]:
    """Return names other files import from the source file, which must stay importable there."""
    names: set[str] = set()
    for path in files:
        if path == item.source:
            continue
        for binding in import_bindings(parsed.get(path).module).values():
            if binding.kind == "from" and resolve(path, binding.module or None, binding.level) in item.source_names:
                names.add(binding.imported)
    return names


def _edited_source(
    root: Path, file: PyFile, item: Moved, chosen: list[int], inside: set[int], shared: set[str],
) -> cst.Module:
    """Return the source without the moved statements, importing what stays behind still uses."""
    body = file.module.body
    staying = [statement for index, statement in enumerate(body) if index not in chosen]
    still_used = sorted({use.name for use in uses(file, descendants(staying))
                         if use.name in item.names and not use.from_import})
    prune = _prunable(file, inside, shared)
    new_body = _drop_imports(staying, prune)
    target = canonical_name(root, item.target)
    if still_used:
        new_body = insert_imports(new_body, [f"from {target} import {', '.join(still_used)}"])
    new_body = with_lazy_names(file.path, new_body, {name: target for name in item.names})
    return file.module.with_changes(body=new_body)


def _prunable(file: PyFile, inside: set[int], shared: set[str]) -> set[str]:
    """Return top-level import names that only the moved code read, so they leave with it."""
    if file.path.endswith("__init__.py"):
        return set()
    scope = file.scopes[file.module]
    exported = _all_names(file.module)
    result = set()
    for name in import_bindings(file.module):
        if name in exported or name in shared or name.startswith("__"):
            continue
        reads = [access.node for assignment in scope.assignments[name] for access in assignment.references]
        if reads and all(id(node) in inside for node in reads):
            result.add(name)
    return result


def _all_names(module: cst.Module) -> set[str]:
    """Return the strings listed in a top-level __all__."""
    names: set[str] = set()
    for statement in module.body:
        if "__all__" not in bound_names(statement):
            continue
        names.update(_strings(statement))
    return names


def _strings(node: cst.CSTNode) -> set[str]:
    """Return every plain string value inside a node."""
    found: set[str] = set()

    class _Collect(cst.CSTVisitor):
        def visit_SimpleString(self, string: cst.SimpleString) -> None:
            if isinstance(string.evaluated_value, str):
                found.add(string.evaluated_value)

    node.visit(_Collect())
    return found


def _drop_imports(body: list[cst.BaseStatement], prune: set[str]) -> list[cst.BaseStatement]:
    """Remove pruned import names, handing the comments above a removed line to the next statement."""
    result: list[cst.BaseStatement] = []
    carried: list[cst.EmptyLine] = []
    for statement in body:
        if carried:
            statement = statement.with_changes(leading_lines=joined_lines(carried, statement.leading_lines))
            carried = []
        if not prune or not is_import(statement):
            result.append(statement)
            continue
        smalls = [kept for small in statement.body if not isinstance(kept := keep_bindings(small, prune),
                                                                       cst.RemovalSentinel)]
        if smalls:
            result.append(statement.with_changes(body=smalls))
        else:
            carried = list(statement.leading_lines)
    return result


def _build_target(parsed: Files, plan_move: Move, taken: list[_Taken], moved: list[Moved]) -> None:
    """Write the moved statements into the module's file, with the imports they need."""
    futures = {item.future for item in taken}
    needs = _merged_needs(taken, plan_move)
    texts = [text for item in taken for text in item.texts]
    stars = sorted({star for item in taken for star in item.stars})
    root = parsed.root
    path = root / plan_move.target
    if path.exists():
        file = parsed.get(plan_move.target)
        needs = _against_target(root, file, plan_move, needs, futures, moved)
        module = _appended(file.module, texts)
    else:
        if len(futures) > 1:
            raise _late(plan_move, "Its definitions come from files with different from __future__ imports, so one "
                        "file cannot keep them all as they were.", "Put definitions from files with different from "
                        "__future__ imports in separate modules.")
        module = _new_module(plan_move.purpose, futures.pop(), texts, taken[0].newline)
    statements = sorted({need.statement for need in needs.values()}, key=_import_order)
    body = insert_imports(list(module.body), statements + stars)
    write_file(root, plan_move.target, module.with_changes(body=body))
    parsed.forget(plan_move.target)


def _import_order(statement: str) -> tuple[int, str]:
    """Sort plain imports first, then absolute from-imports, then relative ones."""
    if statement.startswith("import "):
        return 0, statement
    return (2 if statement.startswith("from .") else 1), statement


def _late(plan_move: Move, problem: str, change: str) -> Exception:
    """Return the error for a blocker found only while the module's file is built."""
    return blocked([Blocker(plan_move.target, 0, problem, change)], f"Cannot move module {plan_move.module}. ")


def _merged_needs(taken: list[_Taken], plan_move: Move) -> dict[str, _Need]:
    """Join the needs of every source, stopping when one name would mean two things."""
    merged: dict[str, _Need] = {}
    for item in taken:
        for name, need in item.needs.items():
            if name in merged and merged[name].key != need.key:
                raise _late(plan_move, f"The moved code uses {name} for two different things, so one file cannot "
                            "hold it.", f"Put the definitions that mean different things by {name} in separate "
                            "modules.")
            merged[name] = need
    return merged


def _against_target(
    root: Path, file: PyFile, plan_move: Move, needs: dict[str, _Need], futures: set, moved: list[Moved],
) -> dict[str, _Need]:
    """Check the existing module file can take the moved code and return the imports it still lacks."""
    if futures - {_future(file.module)}:
        raise _late(plan_move, f"{plan_move.target} has different from __future__ imports than the moved code, so "
                    "its annotations would behave differently.", "Give the module another name, so its file is new.")
    bindings = import_bindings(file.module)
    defined = {name for statement in file.module.body for name in bound_names(statement)}
    _check_room(file, plan_move, moved, bindings, defined)
    result = {}
    for name, need in needs.items():
        if name in defined or (name in bindings and binding_key(root, file.path, bindings[name]) != need.key):
            raise _late(plan_move, f"The moved code needs {name}, and {plan_move.target} already uses that name for "
                        "something else.", "Give the module another name, or rename one of the two.")
        if name not in bindings:
            result[name] = need
    return result


def _check_room(
    file: PyFile, plan_move: Move, moved: list[Moved], bindings: dict[str, Binding], defined: set[str],
) -> None:
    """Stop when the module file already has its own thing under a moved name."""
    for item in moved:
        for name in item.names:
            binding = bindings.get(name)
            if name in defined or (binding is not None and not _binds_moved(file.path, binding, [item])):
                raise blocked([Blocker(plan_move.target, 0, f"Cannot move {name} into {plan_move.target}, which "
                                       f"already has its own {name}.", "Give the module another name, or rename "
                                       "one of the two.")])


def _appended(module: cst.Module, texts: list[str]) -> cst.Module:
    """Append statement texts to an existing file, two blank lines apart, in the file's own line endings."""
    newline = module.default_newline
    code = module.code.rstrip("\r\n")
    joined = (newline * 3).join(_with_newline(text, newline).rstrip("\r\n") for text in texts) + newline
    return cst.parse_module(code + newline * 3 + joined if code.strip() else joined)


def _new_module(purpose: str, future: tuple[str, ...], texts: list[str], newline: str) -> cst.Module:
    """Start a new module file with its purpose as the docstring, in the line endings of the moved code."""
    clean = purpose.strip().replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    head = f'"""{clean}"""\n'
    if future:
        head += f"\nfrom __future__ import {', '.join(future)}\n"
    body = "\n\n\n".join(_with_newline(text, "\n").rstrip("\n") for text in texts) + "\n"
    return cst.parse_module(_with_newline(head + "\n\n" + body, newline))


def _with_newline(text: str, newline: str) -> str:
    """Give text one kind of line ending. Python reads both kinds the same, so string values do not change."""
    return text.replace("\r\n", "\n").replace("\n", newline)
