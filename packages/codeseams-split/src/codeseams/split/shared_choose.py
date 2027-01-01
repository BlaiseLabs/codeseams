"""Choose original-file definitions which can become shared modules."""
from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from codeseams.split.blockers import patched_names, span, tied_to_file
from codeseams.split.imports import bound_names, used_names
from codeseams.split.python_split import project_style
from codeseams.split.style import Style


@dataclass
class SharedState:
    """Working state for lowering definitions shared by split helpers."""

    repo: Path
    reports: list[dict]
    ask: object
    style: Style
    orig: str
    pkg_dir: str
    orig_mod: str
    helpers: list[str]
    big: set[str]
    text: str
    lines: list[str]
    tree: ast.Module
    body: list[ast.stmt]
    imports_idx: list[int] = field(default_factory=list)
    tc_idx: list[int] = field(default_factory=list)
    tc_import_of: dict[str, tuple[int, ast.stmt]] = field(default_factory=dict)
    future: bool = False
    defined: dict[str, int] = field(default_factory=dict)
    import_of: dict[str, int] = field(default_factory=dict)
    stmts_of: dict[str, list[int]] = field(default_factory=dict)
    want: set[str] = field(default_factory=set)
    through_orig: bool = False
    move: set[str] = field(default_factory=set)
    stuck: dict[str, list[str]] = field(default_factory=dict)
    deps: dict[str, set[str]] = field(default_factory=dict)
    group: dict[str, str] = field(default_factory=dict)
    mods: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    order: list[str] = field(default_factory=list)
    start: str = "."
    loose: bool = False
    asked_again: str = ""


def is_type_checking(stmt: ast.stmt) -> bool:
    """Say whether a statement is the module's TYPE_CHECKING block."""
    return isinstance(stmt, ast.If) and ast.unparse(stmt.test).split(".")[-1] == "TYPE_CHECKING"


def stmt_uses(stmt: ast.stmt) -> set[str]:
    """Return names read or written anywhere in a statement."""
    return used_names(ast.Module(body=[stmt], type_ignores=[]))


def changed_name(stmt: ast.stmt, defined: set[str]) -> str | None:
    """Find an existing name changed by an otherwise unbound statement."""
    if bound_names(stmt) - {name for name in defined if False}:
        bound = bound_names(stmt)
        if bound and not (bound <= defined and isinstance(stmt, (ast.If, ast.Try))):
            return None
    roots = changed_roots(stmt)
    return next((root for root in roots if root in defined), None)


def changed_roots(stmt: ast.stmt) -> list[str]:
    """Collect roots of assignments and mutating method calls."""
    roots = []
    for item in ast.walk(stmt):
        if isinstance(item, (ast.Attribute, ast.Subscript)) and isinstance(item.ctx, ast.Store):
            value = item.value
            while isinstance(value, (ast.Attribute, ast.Subscript)):
                value = value.value
            if isinstance(value, ast.Name):
                roots.append(value.id)
        if is_mutating_call(item):
            roots.append(item.func.value.id)
    return roots


def is_mutating_call(item: ast.AST) -> bool:
    """Recognise common in-place calls on a named object."""
    return (
        isinstance(item, ast.Call)
        and isinstance(item.func, ast.Attribute)
        and isinstance(item.func.value, ast.Name)
        and item.func.attr in ("update", "append", "extend", "add", "setdefault", "register")
    )


def make_state(repo: Path, reports: list[dict], ask: object) -> SharedState:
    """Read the original module and create the lowering working state."""
    repo = repo.resolve()
    orig = reports[0]["file"]
    text = (repo / orig).read_text()
    return SharedState(
        repo, reports, ask, project_style(repo), orig, str(Path(orig).parent), Path(orig).stem,
        [part["module"] for report in reports for part in report["parts"]],
        {report["class"] for report in reports} | {part["name"] for report in reports for part in report["parts"]},
        text, text.splitlines(keepends=True), ast.parse(text), ast.parse(text).body,
    )


def find_movable(state: SharedState) -> None:
    """Find helper dependencies that can leave the original module."""
    find_source_facts(state)
    find_statement_owners(state)
    find_helper_wants(state)
    close_movable_dependencies(state)
    keep_dependencies_of_stuck_names(state)
    state.deps = {name: dependencies(state, name) & state.move - {name} for name in state.move}


def find_source_facts(state: SharedState) -> None:
    """Index imports, type-only imports, and definitions in the source."""
    state.imports_idx = [i for i, stmt in enumerate(state.body) if isinstance(stmt, (ast.Import, ast.ImportFrom))]
    state.tc_idx = [i for i, stmt in enumerate(state.body) if is_type_checking(stmt)]
    state.tc_import_of |= type_only_imports(state)
    state.future = any(isinstance(item, ast.ImportFrom) and item.module == "__future__" for item in state.body)
    for i, stmt in enumerate(state.body):
        if i not in state.imports_idx and i not in state.tc_idx:
            for name in bound_names(stmt):
                state.defined.setdefault(name, i)
    state.import_of = {name: i for i in state.imports_idx for name in bound_names(state.body[i])}


def type_only_imports(state: SharedState) -> dict[str, tuple[int, ast.stmt]]:
    """Map each name imported only for type checkers to its block and its import."""
    imports = [(i, item) for i in state.tc_idx for item in state.body[i].body if isinstance(item, (ast.Import, ast.ImportFrom))]
    return {name: (i, item) for i, item in imports for name in bound_names(item)}


def find_statement_owners(state: SharedState) -> None:
    """Associate definitions and their following mutations with a name."""
    owner = {}
    for i, stmt in enumerate(state.body):
        if skip_owner(stmt, i, state.tc_idx):
            continue
        bound = bound_names(stmt)
        if bound:
            owner[i] = min(bound, key=lambda name: state.defined[name])
        elif changed := changed_name(stmt, set(state.defined)):
            owner[i] = changed
    for i, name in owner.items():
        state.stmts_of.setdefault(name, []).append(i)


def skip_owner(stmt: ast.stmt, index: int, type_checks: list[int]) -> bool:
    """Say whether a source statement cannot belong to a movable definition."""
    is_import = isinstance(stmt, (ast.Import, ast.ImportFrom))
    return is_import or (isinstance(stmt, ast.Expr) and index == 0) or index in type_checks


def find_helper_wants(state: SharedState) -> None:
    """Read names that helper modules currently import from the original."""
    for helper in state.helpers:
        for stmt in ast.parse((state.repo / helper).read_text()).body:
            if isinstance(stmt, ast.ImportFrom) and stmt.level == 1 and stmt.module == state.orig_mod:
                state.want |= {alias.name for alias in stmt.names}
            if imports_original_module(stmt, state.orig_mod):
                state.through_orig = True
    state.want &= set(state.defined)


def imports_original_module(stmt: ast.stmt, orig_mod: str) -> bool:
    """Say whether a relative package import names the original module."""
    return (
        isinstance(stmt, ast.ImportFrom) and stmt.level == 1 and stmt.module is None
        and any(alias.name == orig_mod for alias in stmt.names)
    )


def close_movable_dependencies(state: SharedState) -> None:
    """Close helper wants over safe definitions they depend on."""
    rebound = {name for item in ast.walk(state.tree) if isinstance(item, ast.Global) for name in item.names}
    todo = sorted(state.want)
    patched = set(patched_names(state.repo / state.orig))
    while todo:
        name = todo.pop()
        if name in state.move or name in state.stuck:
            continue
        needed = dependencies(state, name) - {name}
        tied = tied_names(state, name, rebound)
        hit = tied | (needed & state.big) | ({name} & patched) | (needed & patched)
        if hit:
            state.stuck[name] = sorted(hit)
        else:
            state.move.add(name)
            todo += sorted((needed & set(state.defined)) - state.move)


def dependencies(state: SharedState, name: str) -> set[str]:
    """Return all names mentioned by statements belonging to a definition."""
    indices = state.stmts_of.get(name, [state.defined[name]])
    return set().union(*(stmt_uses(state.body[index]) for index in indices))


def tied_names(state: SharedState, name: str, rebound: set[str]) -> set[str]:
    """Return the reason a definition is tied to this particular file."""
    indices = state.stmts_of.get(name, [state.defined[name]])
    tied = name in rebound or any(tied_to_file(state.body[index]) for index in indices)
    return {"__name__/__file__/global"} if tied else set()


def keep_dependencies_of_stuck_names(state: SharedState) -> None:
    """Keep every moved definition which relies on one already stuck."""
    changed = True
    while changed:
        changed = False
        for name in sorted(state.move):
            hit = dependencies(state, name) & set(state.stuck)
            if hit:
                state.move.discard(name)
                state.stuck[name] = sorted(hit)
                changed = True


def ask_and_group(state: SharedState) -> None:
    """Ask for job-based module groups and fill omissions deterministically."""
    answer = json.loads(re.search(r"\{.*\}", state.ask(grouping_question(state)), re.DOTALL).group(0))
    for module in answer["modules"]:
        add_model_group(state, module, names_beside(state))
    fill_omitted_groups(state)


def grouping_question(state: SharedState) -> str:
    """The prompt that asks for the groups."""
    return group_prompt(state, names_beside(state), definition_rows(state))


def names_beside(state: SharedState) -> list[str]:
    """Module and folder names already taken next to the file."""
    beside = list((state.repo / state.pkg_dir).iterdir())
    return sorted({path.stem for path in beside if path.suffix == ".py" or (path.is_dir() and path.name.isidentifier())})


def definition_rows(state: SharedState) -> list[str]:
    """Describe movable definitions for the grouping prompt."""
    rows = []
    for name in sorted(state.move, key=lambda item: state.defined[item]):
        stmt = state.body[state.defined[name]]
        indices = state.stmts_of.get(name, [state.defined[name]])
        kind = type(stmt).__name__
        size = sum(span(state.body[index]) for index in indices)
        doc = first_doc_line(stmt)
        base = ",".join(ast.unparse(item) for item in stmt.bases) if isinstance(stmt, ast.ClassDef) else ""
        row = f"- {name} ({kind}{' of ' + base if base else ''}, {size} lines){': ' + doc if doc else ''}"
        rows.append(row + (f" | uses {', '.join(sorted(state.deps[name]))}" if state.deps[name] else ""))
    return rows


def first_doc_line(stmt: ast.stmt) -> str:
    """Return the short docstring description used in the model prompt."""
    if not isinstance(stmt, (ast.ClassDef, ast.FunctionDef)):
        return ""
    return (ast.get_docstring(stmt) or "").split("\n")[0][:80]


def group_prompt(state: SharedState, existing: list[str], rows: list[str]) -> str:
    """Build the unchanged grouping request sent to the planning model."""
    intro = (
        f"These definitions live in {state.orig}{' and are shared by several parts of the code' if not state.loose else ''}. "
        "Put them into a few new\n"
    )
    if state.loose:
        intro += ("Give every module one job. When its sentence would have to list different jobs, make two modules. "
                  f"Keep each sentence under 100 characters and each module well under 1,000 lines.\n{state.asked_again}")
    return intro + (
        f"modules (two to {most_groups(state)}), grouped by what a newcomer would look for, for example the error "
        "classes together. Name each\n"
        f"module in snake_case for its job; don't reuse these existing module names: {', '.join(existing)}. "
        """Write one plain
sentence saying what each module holds, for a newcomer. Definitions that use each other a lot belong together.

Return only JSON: {"modules":[{"module":"...","doc":"...","names":["..."]}]}

DEFINITIONS
""" + "\n".join(rows)
    )


def most_groups(state: SharedState) -> int:
    """How many modules to ask for at most. A long file of loose code gets one for about every 300 lines."""
    lines = sum(span(state.body[state.defined[name]]) for name in state.move)
    return max(8, lines // 300) if state.loose else 5


def add_model_group(state: SharedState, module: dict, existing: list[str]) -> None:
    """Add one model-suggested group after normalising its module name."""
    name = re.sub(r"[^a-z0-9_]", "", module["module"].lower().removesuffix(".py").split("/")[-1])
    if name in existing or name in [item["module"] for item in state.mods]:
        name += "_shared"
    state.mods.append({"module": name, "doc": module.get("doc", "").strip(), "names": []})
    for definition in module.get("names", []):
        if definition in state.move and definition not in state.group:
            state.group[definition] = name
            state.mods[-1]["names"].append(definition)


def fill_omitted_groups(state: SharedState) -> None:
    """Place definitions omitted by the model beside a dependency when possible."""
    for name in sorted(state.move - set(state.group), key=lambda item: state.defined[item]):
        state.notes.append(f"model left out {name}; put with what it uses")
        target = next((state.group[dep] for dep in state.deps[name] if dep in state.group), state.mods[0]["module"])
        state.group[name] = target
        next(item for item in state.mods if item["module"] == target)["names"].append(name)
