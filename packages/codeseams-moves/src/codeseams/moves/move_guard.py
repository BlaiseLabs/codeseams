"""Find references the mover cannot rewrite, such as dynamic imports and moved names in strings."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import libcst as cst

from codeseams.moves.move_facts import Facts, file_facts
from codeseams.moves.move_files import Blocker, Files, PyFile, blocked, dotted
from codeseams.moves.move_paths import module_names, resolve

_LOADERS = frozenset({"importlib.import_module", "import_module", "__import__", "importlib.__import__"})
_ATTRIBUTE_CALLS = frozenset({"getattr", "setattr", "hasattr", "delattr"})
_OWN_LOAD = "_MOVED[name]"


@dataclass(frozen=True)
class Moved:
    """Names that leave one file for the module's file in one move."""

    source: str
    names: tuple[str, ...]
    target: str
    source_names: frozenset[str]


def moved_from(root: Path, source: str, names: tuple[str, ...], target: str) -> Moved:
    """Describe one source file's part of a move, with every dotted name an import may use for it."""
    return Moved(source, names, target, frozenset(module_names(root, source)))


def candidates(root: Path, files: list[str], moved: list[Moved]) -> list[str]:
    """Return the files that could refer to a moved name, so the rest are never parsed with LibCST.

    A file counts when it imports a moved file, loads modules by name, or holds a string that names a moved
    definition on its old module. A file Python's own parser cannot read always counts.
    """
    modules = {name for item in moved for name in item.source_names}
    strings = {f"{module}{mark}{name}" for item in moved for module in item.source_names for name in item.names
               for mark in ".:"}
    result = []
    for path in files:
        try:
            data = (root / path).read_bytes()
        except OSError:
            continue
        if _may_refer(file_facts(path, data), data, modules, strings):
            result.append(path)
    return result


def _may_refer(facts: Facts | None, data: bytes, modules: set[str], strings: set[str]) -> bool:
    """Say whether a file's facts leave room for a reference to a moved file or definition."""
    if facts is None or facts.loads or facts.imports & modules or facts.strings & strings:
        return True
    text = data.decode("utf-8", errors="replace")
    return any(value in text for value in strings)


CHECKED_HINT = ("If it never loads this project's own code, list the file in runtime_imports_checked in "
                "seams.toml.")


def reference_blockers(
    parsed: Files, files: list[str], moved: list[Moved], checked: frozenset[str] = frozenset(),
) -> list[Blocker]:
    """Return every reference in *files* that no import rewrite can follow, in file and line order.

    An import by a runtime name in a file listed in *checked* is trusted, since the developer read it.
    """
    wanted = {f"{module}{mark}{name}": (name, item) for item in moved for module in sorted(item.source_names)
              for name in item.names for mark in ".:"}
    found: list[Blocker] = []
    for path in files:
        file = parsed.get(path)
        check = _Check(file, moved, _module_bindings(file, moved), wanted, path in checked)
        found.extend(check.blockers())
    return found


def check_references(
    parsed: Files, files: list[str], moved: list[Moved], module: str, checked: frozenset[str] = frozenset(),
) -> None:
    """Stop with MoveError naming the first reference no import rewrite can follow, carrying all of them."""
    found = reference_blockers(parsed, files, moved, checked)
    if found:
        raise blocked(found, f"Cannot move module {module}. ")


def _module_bindings(file: PyFile, moved: list[Moved]) -> dict[str, Moved]:
    """Map local names that hold a moved file's module object to that move."""
    found: dict[str, Moved] = {}
    for node in file.import_nodes:
        if isinstance(node, cst.ImportFrom) and isinstance(node.names, cst.ImportStar):
            continue
        base = _import_base(file, node)
        for alias in node.names:
            item = _moved_module(moved, f"{base}.{dotted(alias.name)}" if base else dotted(alias.name))
            if item is not None:
                found[dotted((alias.asname or alias).name)] = item
    return found


def _moved_module(moved: list[Moved], full: str) -> Moved | None:
    """Return the move that takes the file whose module name is *full*, if any."""
    return next((item for item in moved if full in item.source_names), None)


def _import_base(file: PyFile, node: cst.CSTNode) -> str:
    """Return the module an import-from reads names from, or an empty text for a plain import."""
    if not isinstance(node, cst.ImportFrom):
        return ""
    return resolve(file.path, dotted(node.module) or None, len(node.relative))


@dataclass(frozen=True)
class _CallSite:
    """One call, with whether it sits in a module __getattr__ and the literal loops around it."""

    node: cst.Call
    in_getattr: bool
    loops: tuple[tuple[str, tuple[str, ...]], ...]


@dataclass(frozen=True)
class _Sites:
    """The calls and dotted strings of one file, gathered in one walk and kept with the parsed file."""

    calls: tuple[_CallSite, ...]
    strings: tuple[tuple[cst.CSTNode, str], ...]


def _sites(file: PyFile) -> _Sites:
    """Return the file's calls and dotted strings, walking the tree only the first time."""
    if "reference_sites" not in file.memo:
        collector = _Collector()
        file.module.visit(collector)
        file.memo["reference_sites"] = _Sites(tuple(collector.calls), tuple(collector.strings))
    return file.memo["reference_sites"]


class _Collector(cst.CSTVisitor):
    """Walk a file once and keep each call and each string with a dot or a colon in it."""

    def __init__(self) -> None:
        self.calls: list[_CallSite] = []
        self.strings: list[tuple[cst.CSTNode, str]] = []
        self.function: list[str] = []
        self.loops: list[tuple[str, tuple[str, ...]]] = []

    def visit_For(self, node: cst.For) -> None:
        self.loops.append((dotted(node.target), tuple(_literal_strings(node.iter))))

    def leave_For(self, original_node: cst.For) -> None:
        self.loops.pop()

    def visit_FunctionDef(self, node: cst.FunctionDef) -> None:
        self.function.append(node.name.value)

    def leave_FunctionDef(self, original_node: cst.FunctionDef) -> None:
        self.function.pop()

    def visit_Call(self, node: cst.Call) -> None:
        self.calls.append(_CallSite(node, self.function[-1:] == ["__getattr__"], tuple(self.loops)))

    def visit_SimpleString(self, node: cst.SimpleString) -> None:
        self._string(node, node.evaluated_value)

    def visit_ConcatenatedString(self, node: cst.ConcatenatedString) -> None:
        self._string(node, node.evaluated_value)

    def _string(self, node: cst.CSTNode, value: object) -> None:
        if isinstance(value, str) and ("." in value or ":" in value):
            self.strings.append((node, value))


class _Check:
    """Check one file's calls and strings against one module's moves."""

    def __init__(self, file: PyFile, moved: list[Moved], bindings: dict[str, Moved],
                 wanted: dict[str, tuple[str, Moved]], trusted: bool) -> None:
        self.file, self.moved, self.bindings, self.wanted, self.trusted = file, moved, bindings, wanted, trusted

    def blockers(self) -> list[Blocker]:
        """Return every problem in the file, once each, in line order."""
        sites = _sites(self.file)
        found = [self._call_problem(site) for site in sites.calls]
        found += [self._string_problem(node, value) for node, value in sites.strings if value in self.wanted]
        unique = list(dict.fromkeys(blocker for blocker in found if blocker is not None))
        return sorted(unique, key=lambda blocker: blocker.line)

    def _blocker(self, node: cst.CSTNode, problem: str, change: str) -> Blocker:
        line = self.file.line(node)
        return Blocker(self.file.path, line, f"{self.file.path} line {line} {problem}", change)

    def _call_problem(self, site: _CallSite) -> Blocker | None:
        node = site.node
        name = dotted(node.func)
        if name in _LOADERS and node.args:
            return self._loader_problem(site, node.args[0].value)
        targets = [self.bindings[dotted(arg.value)] for arg in node.args if dotted(arg.value) in self.bindings]
        if not targets:
            return None
        texts = [arg.value.evaluated_value for arg in node.args if isinstance(arg.value, cst.SimpleString)]
        hits = sorted({text for text in texts for item in targets if text in item.names})
        if hits:
            item = next(item for item in targets if hits[0] in item.names)
            return self._blocker(node, f"names {hits[0]} in a string next to its old module.",
                                 _keep_or_change(hits[0], item))
        if name in _ATTRIBUTE_CALLS and len(node.args) > 1 and not texts:
            return self._blocker(node, f"reads a name from {targets[0].source} that is known only when it runs.",
                                 f"Keep every name it can read in {targets[0].source}.")
        return None

    def _loader_problem(self, site: _CallSite, argument: cst.BaseExpression) -> Blocker | None:
        if site.in_getattr and cst.Module([]).code_for_node(argument) == _OWN_LOAD:
            return None
        values = _known_values(argument, site.loops)
        if values is None:
            return None if self.trusted else self._blocker(
                site.node, "imports a module by a name known only when it runs.", CHECKED_HINT)
        for value in values:
            for item in self.moved:
                if value in item.source_names:
                    return self._blocker(site.node, f"imports {item.source} by a name in a string.",
                                         f"Keep {_and(item.names)} in {item.source}, or change the string to the "
                                         f"new file {item.target} after the move.")
        return None

    def _string_problem(self, node: cst.CSTNode, value: str) -> Blocker:
        name, item = self.wanted[value]
        return self._blocker(node, f"names {name} in the string {value!r}.", _keep_or_change(name, item))


def _known_values(argument: cst.BaseExpression, loops: tuple[tuple[str, tuple[str, ...]], ...]) -> list[str] | None:
    """Return the strings an import argument can be: a literal, or a loop over a literal list of them."""
    if isinstance(argument, cst.SimpleString):
        value = argument.evaluated_value
        return [value] if isinstance(value, str) else None
    if isinstance(argument, cst.Name):
        for target, values in reversed(loops):
            if target == argument.value:
                return list(values) or None
    return None


def _keep_or_change(name: str, item: Moved) -> str:
    """Say the two ways past a string that names a moved definition on its old module."""
    return (f"Keep {name} in a module whose file is {item.source}, or change the string to name it on the new "
            f"file {item.target} after the move.")


def _and(names: tuple[str, ...]) -> str:
    """Join names as a, b and c."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _literal_strings(node: cst.BaseExpression) -> list[str]:
    """Return the strings of a literal tuple or list of plain strings, or an empty list for anything else."""
    if not isinstance(node, (cst.Tuple, cst.List)):
        return []
    values = [element.value.evaluated_value for element in node.elements
              if isinstance(element.value, cst.SimpleString)]
    return values if len(values) == len(node.elements) and all(isinstance(v, str) for v in values) else []
