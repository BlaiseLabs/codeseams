"""Read one Python file for a move with LibCST: its statements, imports and the names its code uses."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property, lru_cache
from pathlib import Path

import libcst as cst
import libcst.metadata as md


@dataclass(frozen=True)
class Blocker:
    """One thing that stops a move: the file and line, what is wrong there and what to change."""

    file: str
    line: int
    problem: str
    change: str

    def text(self) -> str:
        """Return the problem and the change as one paragraph."""
        return f"{self.problem} {self.change}".strip()


class MoveError(Exception):
    """The mover met code it cannot move or a reference it cannot rewrite, so it stopped.

    *blockers* lists every blocker the mover found before it stopped, when it looked for more than one.
    """

    def __init__(self, message: str, blockers: Sequence[Blocker] = ()) -> None:
        super().__init__(message)
        self.blockers = tuple(blockers)


def blocked(blockers: Sequence[Blocker], prefix: str = "") -> MoveError:
    """Return a MoveError that says the first blocker and carries them all."""
    return MoveError(f"{prefix}{blockers[0].text()}", blockers)


@dataclass(frozen=True)
class Binding:
    """One name a top-level import statement binds."""

    name: str
    kind: str
    module: str
    level: int
    imported: str
    asname: str | None
    index: int


@dataclass(frozen=True)
class Use:
    """One read of a module-level or builtin name, or of a name nothing in the file binds."""

    name: str
    node: cst.CSTNode
    kind: str
    from_import: bool


class PyFile:
    """A parsed file. Scope, position and parent facts are worked out on first use, since they cost the most."""

    def __init__(self, path: str, module: cst.Module) -> None:
        self.path = path
        self.wrapper = md.MetadataWrapper(module, unsafe_skip_copy=True)  # The tree is fresh and held nowhere else.
        self.memo: dict[str, object] = {}

    @property
    def module(self) -> cst.Module:
        """Return the tree the facts belong to."""
        return self.wrapper.module

    @cached_property
    def scopes(self) -> Mapping[cst.CSTNode, md.Scope | None]:
        """Return the scope of each node."""
        return self.wrapper.resolve(md.ScopeProvider)

    @cached_property
    def positions(self) -> Mapping[cst.CSTNode, md.CodeRange]:
        """Return where each node sits."""
        return self.wrapper.resolve(md.PositionProvider)

    @cached_property
    def parents(self) -> Mapping[cst.CSTNode, cst.CSTNode]:
        """Return the parent of each node."""
        return self.wrapper.resolve(md.ParentNodeProvider)

    @cached_property
    def import_nodes(self) -> list[cst.Import | cst.ImportFrom]:
        """Return every import statement in the file, nested ones too, in source order."""
        found: list[cst.Import | cst.ImportFrom] = []

        class _Imports(cst.CSTVisitor):
            def visit_Import(self, node: cst.Import) -> None:
                found.append(node)

            def visit_ImportFrom(self, node: cst.ImportFrom) -> None:
                found.append(node)

        self.module.visit(_Imports())
        return found

    def line(self, node: cst.CSTNode) -> int:
        """Return the first line of a node."""
        return self.positions[node].start.line


def read_file(root: Path, path: str) -> PyFile:
    """Parse a file as bytes, so its encoding and line endings come back unchanged."""
    return _parsed(path, (root / path).read_bytes())


@lru_cache(maxsize=256)
def _parsed(path: str, data: bytes) -> PyFile:
    """Parse one file's bytes. Trees never change, so a file one move left alone is not parsed again by the next."""
    try:
        module = cst.parse_module(data)
    except cst.ParserSyntaxError as error:
        raise MoveError(f"{path} line {error.raw_line} cannot be parsed, so nothing in it can move.") from error
    return PyFile(path, module)


class Files:
    """Parsed files for one move, each parsed once until the move changes it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._parsed: dict[str, PyFile] = {}

    def get(self, path: str) -> PyFile:
        """Return a parsed file, parsing it on first use."""
        if path not in self._parsed:
            self._parsed[path] = read_file(self.root, path)
        return self._parsed[path]

    def forget(self, path: str) -> None:
        """Drop a file the move has just changed, so the next use reads it again."""
        self._parsed.pop(path, None)


def write_file(root: Path, path: str, module: cst.Module) -> None:
    """Write a tree back as bytes in its own encoding."""
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module.bytes)


def dotted(node: cst.BaseExpression | None) -> str:
    """Return a dotted name such as a.b.c, or an empty string for anything else."""
    if isinstance(node, cst.Name):
        return node.value
    if isinstance(node, cst.Attribute):
        head = dotted(node.value)
        return f"{head}.{node.attr.value}" if head else ""
    return ""


def bound_names(statement: cst.CSTNode) -> list[str]:
    """Return the names a top-level def, class or assignment binds, in source order."""
    if isinstance(statement, (cst.FunctionDef, cst.ClassDef)):
        return [statement.name.value]
    if not isinstance(statement, cst.SimpleStatementLine):
        return []
    names: list[str] = []
    for small in statement.body:
        if isinstance(small, cst.Assign):
            names.extend(name for target in small.targets for name in _target_names(target.target))
        elif isinstance(small, cst.AnnAssign):
            names.extend(_target_names(small.target))
    return names


def _target_names(node: cst.BaseExpression) -> list[str]:
    """Return simple and unpacked names in one assignment target."""
    if isinstance(node, cst.Name):
        return [node.value]
    if isinstance(node, (cst.Tuple, cst.List)):
        return [name for element in node.elements for name in _target_names(element.value)]
    return []


def import_bindings(module: cst.Module) -> dict[str, Binding]:
    """Map each name bound by a top-level import statement to how it was imported."""
    result: dict[str, Binding] = {}
    for index, statement in enumerate(module.body):
        if not isinstance(statement, cst.SimpleStatementLine):
            continue
        for small in statement.body:
            for binding in _bindings(small, index):
                result[binding.name] = binding
    return result


def guarded_imports(module: cst.Module) -> set[str]:
    """Return the names bound by imports inside module-level if, try and with blocks, never inside functions."""
    found: set[str] = set()

    class _Guarded(cst.CSTVisitor):
        def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
            return False

        def visit_ClassDef(self, node: cst.ClassDef) -> bool:
            return False

        def visit_SimpleStatementLine(self, node: cst.SimpleStatementLine) -> bool:
            found.update(binding.name for small in node.body for binding in _bindings(small, 0))
            return False

    for statement in module.body:
        if not isinstance(statement, cst.SimpleStatementLine):
            statement.visit(_Guarded())
    return found


def _bindings(small: cst.BaseSmallStatement, index: int) -> list[Binding]:
    """Return the bindings of one import, or none for any other statement."""
    if isinstance(small, cst.Import):
        return [Binding(_asname(alias) or dotted(alias.name), "import", dotted(alias.name), 0, "", _asname(alias),
                        index) for alias in small.names]
    if not isinstance(small, cst.ImportFrom) or isinstance(small.names, cst.ImportStar):
        return []
    module, level = dotted(small.module), len(small.relative)
    return [Binding(_asname(alias) or dotted(alias.name), "from", module, level, dotted(alias.name), _asname(alias),
                    index) for alias in small.names]


def _asname(alias: cst.ImportAlias) -> str | None:
    """Return the alias name of an import alias, if it has one."""
    if alias.asname is None:
        return None
    return dotted(alias.asname.name) or None


def descendants(nodes: list[cst.CSTNode]) -> set[int]:
    """Return the ids of every node inside the given nodes, the nodes included."""
    found: set[int] = set()

    class _Collect(cst.CSTVisitor):
        def on_visit(self, node: cst.CSTNode) -> bool:
            found.add(id(node))
            return True

    for node in nodes:
        node.visit(_Collect())
    return found


def accesses(file: PyFile) -> list[md.Access]:
    """Return every name read in the file, in source order."""
    seen: dict[int, md.Access] = {}
    for scope in {id(scope): scope for scope in file.scopes.values() if scope is not None}.values():
        for access in scope.accesses:
            seen[id(access)] = access
    return sorted(seen.values(), key=lambda access: _position(file, access.node))


def _position(file: PyFile, node: cst.CSTNode) -> tuple[int, int]:
    """Return a sortable start position for a node."""
    start = file.positions[node].start
    return start.line, start.column


def uses(file: PyFile, inside: set[int]) -> list[Use]:
    """Return reads of module-level, builtin or unbound names made inside the given node ids."""
    result = []
    for access in accesses(file):
        if id(access.node) not in inside:
            continue
        kind = _kind(access)
        if kind:
            from_import = any(isinstance(item, md.ImportAssignment) for item in access.referents)
            result.append(Use(_access_name(access), access.node, kind, from_import))
    return result


def _access_name(access: md.Access) -> str:
    """Return the name a read refers to, also when it sits in a string annotation."""
    referents = sorted(access.referents, key=lambda item: item.name)
    if referents:
        return referents[0].name
    node = access.node
    if isinstance(node, cst.SimpleString):
        value = node.evaluated_value
        return value if isinstance(value, str) else ""
    return node.value if isinstance(node, cst.Name) else dotted(node)


def _kind(access: md.Access) -> str:
    """Say whether a read reaches a module-level name, a builtin, nothing, or only a local name."""
    referents = list(access.referents)
    if not referents:
        return "unknown"
    if any(isinstance(item.scope, md.GlobalScope) for item in referents):
        return "global"
    if all(isinstance(item.scope, md.BuiltinScope) for item in referents):
        return "builtin"
    return ""
