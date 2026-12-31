"""Collect model-free structure facts from Python, JavaScript and TypeScript source files."""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from pathlib import Path

from codeseams.package_map.purpose import docstring_has_purpose
from codeseams.source_files import is_js, physical_line_count, source_paths
from codeseams.scoring.structure_js import js_file_facts

_physical_line_count = physical_line_count  # Kept for modules that import the old private name.

VAGUE_NAMES = frozenset({"utils", "helpers", "misc", "common", "core", "base", "stuff", "manager"})


@dataclass(frozen=True)
class FunctionFact:
    """Describe one function that exceeds a structure threshold."""

    path: str
    name: str
    lines: int
    complexity: int

    @property
    def qualified_name(self) -> str:
        """Return the name people use to find the function."""
        return f"{self.path}:{self.name}"

    def report(self) -> dict[str, object]:
        """Return the stable JSON form of this fact."""
        result = asdict(self)
        result["function"] = self.qualified_name
        return result


def collect_facts(root: Path, settings: object, warn: Callable[[str], None] | None = None) -> dict[str, object]:
    """Collect all structure facts for the source under *root*. Node starts only when JS or TS files are present."""
    files = _all_file_facts(root, settings, warn)
    source_lines = sum(item["lines"] for item in files)
    largest = max(files, key=lambda item: (item["lines"], item["path"]), default=None)
    functions = [function for item in files for function in item["functions"]]
    max_file_lines = settings.get("max_file_lines")
    max_complexity = settings.get("max_complexity")
    max_function_lines = settings.get("max_function_lines")
    return {
        "source_files": len(files),
        "source_lines": source_lines,
        "largest_file": _largest(largest, source_lines),
        "files_over_line_limit": _file_list(files, max_file_lines),
        "functions_over_complexity": _function_list(functions, "complexity", max_complexity),
        "functions_over_line_limit": _function_list(functions, "lines", max_function_lines),
        "files_without_purpose": [item["path"] for item in files if item["code"] and not item["has_purpose"]],
        "vague_module_names": [item["path"] for item in files if Path(item["path"]).stem.lower() in VAGUE_NAMES],
    }


def _all_file_facts(root: Path, settings: object, warn: Callable[[str], None] | None) -> list[dict[str, object]]:
    """Read the Python files here and the JS and TS files through the helper, in path order."""
    paths = source_paths(root, settings)
    python = [fact for path in paths if not is_js(path) and (fact := _file_fact(root, path)) is not None]
    scripts = [_with_function_facts(fact) for fact in js_file_facts(root, [path for path in paths if is_js(path)], warn)]
    return sorted(python + scripts, key=lambda item: item["path"])


def _with_function_facts(fact: dict[str, object]) -> dict[str, object]:
    """Give a JS or TS file fact the same function records Python facts carry."""
    functions = [
        FunctionFact(path=fact["path"], name=item["name"], lines=item["lines"], complexity=item["complexity"])
        for item in fact["functions"]
    ]
    return {**fact, "functions": functions}


def _file_fact(root: Path, path: Path) -> dict[str, object] | None:
    """Read and parse one Python source file, skipping unreadable source."""
    try:
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(path))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return None
    lines = physical_line_count(text)
    functions = _functions(tree, root, path)
    return {
        "path": path.relative_to(root).as_posix(),
        "lines": lines,
        "code": bool(_code_nodes(tree)),
        "has_purpose": docstring_has_purpose(ast.get_docstring(tree, clean=False)),
        "functions": functions,
    }


def _code_nodes(tree: ast.Module) -> list[ast.stmt]:
    """Return top-level nodes that are actual code rather than a docstring."""
    nodes = list(tree.body)
    if nodes and isinstance(nodes[0], ast.Expr) and isinstance(nodes[0].value, ast.Constant) and isinstance(nodes[0].value.value, str):
        nodes.pop(0)
    return nodes


def _functions(tree: ast.Module, root: Path, path: Path) -> list[FunctionFact]:
    """Find functions without counting nested functions in their parent."""
    result: list[FunctionFact] = []
    relative = path.relative_to(root).as_posix()
    for node, name in _function_nodes(tree):
        result.append(
            FunctionFact(
                path=relative,
                name=name,
                lines=node.end_lineno - node.lineno + 1,
                complexity=cognitive_complexity(node),
            )
        )
    return result


def _function_nodes(node: ast.AST, prefix: str = "") -> Iterable[tuple[ast.AST, str]]:
    """Yield all functions and methods with a useful qualified name."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            name = f"{prefix}{child.name}"
            yield child, name
            yield from _function_nodes(child, f"{name}.")
        elif isinstance(child, ast.ClassDef):
            yield from _function_nodes(child, f"{prefix}{child.name}.")
        elif not isinstance(child, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef)):
            yield from _function_nodes(child, prefix)


function_nodes = _function_nodes  # The public name, for untangle, which measures one file the same way.


def cognitive_complexity(function: ast.AST) -> int:
    """Calculate Sonar-style cognitive complexity for one Python function."""
    visitor = _ComplexityVisitor(function.name)  # type: ignore[attr-defined]
    for statement in function.body:  # type: ignore[attr-defined]
        visitor.visit(statement)
    return visitor.score


class _ComplexityVisitor(ast.NodeVisitor):
    """Visit one function while tracking control-flow nesting."""

    def __init__(self, function_name: str) -> None:
        self.function_name = function_name
        self.nesting = 0
        self.score = 0

    def _control(self, node: ast.AST) -> None:
        self.score += 1 + self.nesting
        self.nesting += 1
        self.generic_visit(node)
        self.nesting -= 1

    visit_ExceptHandler = _control
    visit_IfExp = _control
    visit_Match = _control

    def _loop(self, node: ast.For | ast.AsyncFor | ast.While) -> None:
        """Score a loop and its optional ``else`` branch."""
        self.score += 1 + self.nesting
        self.visit(node.target) if hasattr(node, "target") else None
        self.visit(node.iter) if hasattr(node, "iter") else self.visit(node.test)
        self.nesting += 1
        for statement in node.body:
            self.visit(statement)
        self.nesting -= 1
        if node.orelse:
            self.score += 1
            for statement in node.orelse:
                self.visit(statement)

    visit_For = _loop
    visit_AsyncFor = _loop
    visit_While = _loop

    def visit_If(self, node: ast.If) -> None:
        """Count ``elif`` as a peer of its preceding ``if``."""
        self.score += 1 + self.nesting
        self.visit(node.test)
        self.nesting += 1
        for statement in node.body:
            self.visit(statement)
        if _is_elif(node):
            self.nesting -= 1
            self._elif(node.orelse[0])
            return
        if node.orelse:
            self.score += 1
        for statement in node.orelse:
            self.visit(statement)
        self.nesting -= 1

    def _elif(self, node: ast.If) -> None:
        """Score an ``elif`` as one break, rather than a nested ``if``."""
        self.score += 1
        self.visit(node.test)
        self.nesting += 1
        for statement in node.body:
            self.visit(statement)
        self.nesting -= 1
        if _is_elif(node):
            self._elif(node.orelse[0])
        else:
            if node.orelse:
                self.score += 1
            self.nesting += 1
            for statement in node.orelse:
                self.visit(statement)
            self.nesting -= 1

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        """Count each logical expression, including nested expressions."""
        self.score += 1
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if _is_recursive_call(node.func, self.function_name):
            self.score += 1
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        """Nested functions are measured separately."""

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_Lambda = visit_FunctionDef


def _is_recursive_call(node: ast.expr, function_name: str) -> bool:
    """Recognise direct recursion, the only form resolvable from local AST."""
    return isinstance(node, ast.Name) and node.id == function_name


def _is_elif(node: ast.If) -> bool:
    """Tell an ``elif`` AST node from an ``if`` nested in an ``else`` block."""
    return (
        len(node.orelse) == 1
        and isinstance(node.orelse[0], ast.If)
        and node.orelse[0].col_offset == node.col_offset
    )


def _largest(largest: dict[str, object] | None, source_lines: int) -> dict[str, object] | None:
    """Format the largest-file fact, including its one-decimal percentage."""
    if largest is None:
        return None
    lines = largest["lines"]
    return {"path": largest["path"], "lines": lines, "share_pct": round(100 * lines / source_lines, 1)}


def _file_list(files: list[dict[str, object]], limit: int) -> list[dict[str, object]]:
    """Return files above the configured physical-line threshold."""
    return [{"path": item["path"], "lines": item["lines"]} for item in files if item["lines"] > limit]


def _function_list(functions: list[FunctionFact], field: str, limit: int) -> list[dict[str, object]]:
    """Return functions above one threshold in source order."""
    return [function.report() for function in functions if getattr(function, field) > limit]
