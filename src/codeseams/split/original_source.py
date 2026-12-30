"""Hold one file while its class is being split, parsed once, with the plan and everything the steps note down."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

from codeseams.split.blockers import is_private, mangled, patched_names
from codeseams.split.force import force_text
from codeseams.split.imports import bound_names
from codeseams.split.names import span_with_decorators
from codeseams.split.reasons import SplitRefused
from codeseams.split.style import Style

Function = ast.FunctionDef | ast.AsyncFunctionDef
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass
class Source:
    """The original file, the class to split and the plan for it."""

    repo: Path
    plan: dict
    style: Style
    text: str
    levels: set[str]
    patched: dict
    forced: list[dict]
    renamed: dict[str, str]  # a forced private method to the name Python stores it under
    lines: list[str] = field(init=False)
    tree: ast.Module = field(init=False)
    cls: ast.ClassDef = field(init=False)
    methods: dict[str, list[Function]] = field(default_factory=dict)  # a property's getter and setter move together
    where: dict[str, tuple[int, str]] = field(default_factory=dict)  # name to its statement's index, import or def
    typed_where: dict[str, ast.stmt] = field(default_factory=dict)  # names imported under `if TYPE_CHECKING:`
    late_for: dict[int, list[str]] = field(default_factory=dict)
    hoist: set[int] = field(default_factory=set)
    report: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.lines, self.tree = self.text.splitlines(keepends=True), ast.parse(self.text)
        self.cls = next(n for n in self.tree.body if isinstance(n, ast.ClassDef) and n.name == self.name)
        for item in self.cls.body:
            if isinstance(item, FUNCTIONS):
                self.methods.setdefault(item.name, []).append(item)
        self._find_names()
        self.report = {"file": self.plan["file"], "class": self.name, "parts": [], "hoisted": [], "refused": [], "kept_imports": [],
                       "removed_imports": [], "force": sorted(self.levels), "forced_edits": self.forced}

    def _find_names(self) -> None:
        for index, item in enumerate(self.tree.body):
            if isinstance(item, ast.If) and ast.unparse(item.test).split(".")[-1] == "TYPE_CHECKING":
                imports = [x for x in item.body if isinstance(x, (ast.Import, ast.ImportFrom))]
                self.typed_where.update({name: x for x in imports for name in bound_names(x)})
                continue
            for name in bound_names(item):
                self.where.setdefault(name, (index, "import" if isinstance(item, (ast.Import, ast.ImportFrom)) else "def"))

    @property
    def name(self) -> str:
        return self.plan["class"]

    @property
    def file_name(self) -> str:
        return Path(self.plan["file"]).name

    @property
    def module(self) -> str:
        return Path(self.plan["file"]).stem

    @property
    def listed(self) -> list[str]:
        """Every method the plan moves, in its order."""
        return [name for part in self.plan["parts"] for name in part["methods"]]

    @property
    def first(self) -> dict[str, Function]:
        return {name: found[0] for name, found in self.methods.items()}

    @property
    def future(self) -> bool:
        """Say whether annotations stay text, through `from __future__ import annotations`."""
        return any(isinstance(x, ast.ImportFrom) and x.module == "__future__" and any(a.name == "annotations" for a in x.names)
                   for x in self.tree.body)

    def chain(self) -> list[ast.ClassDef]:
        """The class, then every parent written in the same file."""
        here = {n.name: n for n in self.tree.body if isinstance(n, ast.ClassDef)}
        found, todo = [], [self.cls]
        while todo:
            item = todo.pop(0)
            found.append(item)
            todo += [here[base.id] for base in item.bases if isinstance(base, ast.Name) and base.id in here]
        return found

    def with_comments(self, item: ast.stmt) -> tuple[int, int]:
        """Return the lines of a top-level definition with its decorators and the comments right above it."""
        start = span_with_decorators(item)
        while start > 0 and self.lines[start - 1].strip().startswith("#"):
            start -= 1
        return start, item.end_lineno


def open_source(repo: Path, plan: dict, style: Style) -> Source:
    """Read the file and make the forced edits, if any were asked for, before anything moves."""
    path = repo / plan["file"]
    text, levels, patched = path.read_text(), set(plan.get("force", [])), patched_names(path)
    forced: list[dict] = []
    renamed = {}
    moved = [name for part in plan["parts"] for name in part["methods"]]
    if levels:
        text, forced = force_text(text, plan["class"], moved, levels, patched, path.stem)
    if "private" in levels:
        renamed = {name: mangled(plan["class"], name) for name in moved if is_private(name)}
        parts = [{**part, "methods": [renamed.get(name, name) for name in part["methods"]]} for part in plan["parts"]]
        plan = {**plan, "parts": parts}
    source = Source(repo, plan, style, text, levels, patched, forced, renamed)
    _check_listed(source)
    return source


def _check_listed(source: Source) -> None:
    listed = source.listed
    twice = {name for name in listed if listed.count(name) > 1}
    if twice:
        raise SplitRefused(f"listed twice: {sorted(twice)}")
    for name in listed:
        if name not in source.methods:
            raise SplitRefused(f"{source.name} has no method {name}")
