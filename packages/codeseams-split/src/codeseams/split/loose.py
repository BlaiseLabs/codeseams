"""Split a big Python file of loose functions and values into modules beside it, moving each one word for word.

What moves never needs anything that stays, so the new files never import the old one back. Anything the tests swap on the
file stays, and so does whatever uses it, so the project's own tests keep testing the same code.
"""

from __future__ import annotations

import ast
import re
import textwrap
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from codeseams.split.blockers import code_root, patched_names, rebound, span, test_files, tied_to_file
from codeseams.split.imports import bound_names, marked_import, member_order, sectioned, used_names, wrap_import
from codeseams.split.reasons import SplitRefused
from codeseams.split.shared_choose import (
    SharedState,
    ask_and_group,
    dependencies,
    find_source_facts,
    find_statement_owners,
    grouping_question,
    make_state,
)
from codeseams.split.shared_group import break_group_loops
from codeseams.split.shared_write import (
    module_contents,
    module_imports,
    moved_line_numbers,
    sibling_imports,
    statement_text,
)
from codeseams.split.tidy import tidy_imports
from codeseams.split.verdict import LONG_FILE

WORTH = 100  # lines. Moving fewer than this is not worth a new file
WHY = {
    "swapped": ("the tests swap a name they use", (
        "The tests replace a name inside this file while they run. Moved code would miss the swap, and the test could pass "
        "without testing anything.")),
    "own_file": ("tied to this file", "It uses a value that gets reset, or the file's own name, so it would mean something else elsewhere."),
    "together": ("made together with other names, or while the file loads", "Moving it could change the order things happen in."),
    "follows": ("uses something that stays", "Moving it would make the new file and this one import each other."),
}
FORCE: dict[str, str] = {}


def loose_state(repo: Path, file: str, ask: Callable[[str], str] | None = None) -> SharedState | None:
    """Work out which loose definitions of a file can move, or None when new files beside it could not be imported."""
    state = make_state(repo, [{"file": file, "class": "", "parts": []}], ask)
    stars = any(alias.name == "*" for item in ast.walk(state.tree) if isinstance(item, ast.ImportFrom) for alias in item.names)
    if stars or not (state.repo / file).with_name("__init__.py").exists():
        return None
    state.start = _start(state)
    state.loose = True
    find_source_facts(state)
    find_statement_owners(state)
    for name in set(state.defined) & set(state.import_of) - _named_here(state):
        del state.defined[name]  # os.environ["X"] = 1 changes os, and doesn't make it
        state.stmts_of.pop(name, None)
    state.want = set(state.defined)
    state.stuck = _held_here(state)
    _keep_users(state)
    state.move = state.want - set(state.stuck)
    state.deps = {name: dependencies(state, name) & state.move - {name} for name in state.move}
    return state


def loose_report(repo: Path, file: str) -> dict | None:
    """Say how many lines of loose code could move and what holds the rest, or None when it isn't worth it."""
    state = loose_state(repo, file)
    if state is None:
        return None
    lines = len(moved_line_numbers(state))
    if lines < WORTH or len(state.move) < 2:
        return None
    held: dict[str, dict] = {}
    for name, why in state.stuck.items():
        row = held.setdefault(why[0], {"methods": 0, "lines": 0, "places": 0, "examples": []})
        row["methods"] += 1
        row["places"] += 1
        row["lines"] += _size(state, name)
        row["examples"].append((_size(state, name), name))
    for row in held.values():
        row["examples"] = [name for _, name in sorted(row["examples"], reverse=True)[:3]]
    return {"definitions": len(state.move), "lines": lines, "stay": len(state.stuck), "held": held}


def loose_prompt(repo: Path, file: str) -> str:
    """The question split_loose will ask the model, so its size is known first."""
    state = loose_state(repo, file)
    return grouping_question(state) if state else ""


def split_loose(repo: Path, file: str, ask: Callable[[str], str]) -> dict:
    """Move the loose definitions that can go into a few modules the model names, and say what was done."""
    state = loose_state(repo, file, ask)
    if state is None or not state.move:
        raise SplitRefused("Nothing in this file can move on its own")
    _group(state)
    for module in state.mods:
        _write_module(state, module)
    output, gone = _original(state)
    (state.repo / file).write_text(output, encoding="utf-8")
    files = [(Path(file).parent / f"{module['module']}.py").as_posix() for module in state.mods]
    problems = same_definitions(state.text, [output, *((state.repo / name).read_text(encoding="utf-8") for name in files)])
    if problems:
        raise SplitRefused("The split lost or changed code, so it was dropped. " + ". ".join(problems[:5]))
    return {"modules": state.mods, "files": files, "moved": len(state.move), "gone": sorted(gone)}


def _group(state: SharedState) -> None:
    """Have the model group what moves. When a group would be too long a file itself, ask once more and keep the better answer."""
    ask_and_group(state)
    break_group_loops(state)
    sizes = _group_sizes(state)
    if max(sizes.values()) <= LONG_FILE:
        return
    first = state.mods, state.group, state.order
    said = ", ".join(f"{name} came to {lines:,} lines" for name, lines in sizes.items() if lines > LONG_FILE)
    state.mods, state.group, state.order = [], {}, []
    state.asked_again = f"An earlier answer was too lumpy. {said}. Break those up by job, so every module stays under {LONG_FILE * 3 // 5} lines.\n"
    ask_and_group(state)
    break_group_loops(state)
    if max(_group_sizes(state).values()) >= max(sizes.values()):
        state.mods, state.group, state.order = first


def _group_sizes(state: SharedState) -> dict[str, int]:
    return {module["module"]: sum(_size(state, name) for name in module["names"]) for module in state.mods}


def same_definitions(before: str, after: list[str]) -> list[str]:
    """Return what differs between a file and the files it became. Every statement must be there once, with the same code."""
    was, now = Counter(_statements(before)), Counter(item for text in after for item in _statements(text))
    return [f"{_named(code)} is {'missing or changed' if count > now[code] else 'there twice'}"
            for code, count in was.items() if count != now[code]] + [f"{_named(code)} is new" for code in now if code not in was]


def _statements(text: str) -> list[str]:
    """Each top-level statement as its syntax tree, apart from imports and the docstring."""
    body = ast.parse(text).body
    return [ast.dump(item) for index, item in enumerate(body) if not _imports_only(item)
            and not (index == 0 and _is_text(item))]


def _imports_only(item: ast.stmt) -> bool:
    """Say whether a statement is an import, or an if block that holds nothing else."""
    if isinstance(item, ast.If):
        return not item.orelse and all(isinstance(inner, (ast.Import, ast.ImportFrom, ast.Pass)) for inner in item.body)
    return isinstance(item, (ast.Import, ast.ImportFrom))


def _named(code: str) -> str:
    found = re.search(r"(?:name|id)='(\w+)'", code)
    return found.group(1) if found else "A statement"


def _start(state: SharedState) -> str:
    """How the file spells imports from its own package, as a dot or as the package's full name."""
    package = code_root(state.repo, state.orig)[1].rpartition(".")[0]
    froms = [item for item in state.body if isinstance(item, ast.ImportFrom)]
    own = any(not item.level and (item.module or "").split(".")[0] == package.split(".")[0] for item in froms)
    return f"{package}." if own and not any(item.level for item in froms) else "."


def _named_here(state: SharedState) -> set[str]:
    """Names the file gives a value itself, by a definition or a plain assignment."""
    found = {item.name for item in state.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    rest = [item for item in state.body if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    return found | {inner.id for item in rest for inner in ast.walk(item) if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Store)}


def _held_here(state: SharedState) -> dict[str, list[str]]:
    """The definitions that stay for a reason of their own, each with the reason's key first."""
    swapped, reset = set(patched_names(state.repo / state.orig)), rebound(state.tree)
    ran = min((index for index, item in enumerate(state.body) if _runs(item, index)), default=len(state.body))
    held = {}
    for name in state.defined:
        places = state.stmts_of.get(name, [state.defined[name]])
        needed = dependencies(state, name) | {name}
        if needed & swapped:
            held[name] = ["swapped", *sorted(needed & swapped)]
        elif name.startswith("__") or needed & reset or any(tied_to_file(state.body[index], reset) for index in places):
            held[name] = ["own_file"]
        elif any(_shared_statement(state.body[index], index, ran) for index in places):
            held[name] = ["together"]
    return held


def _runs(item: ast.stmt, index: int) -> bool:
    """Say whether a top-level statement does something, and doesn't only give a name to something."""
    return index > 0 and isinstance(item, (ast.Expr, ast.For, ast.While, ast.With, ast.Delete)) and not _is_text(item)


def _shared_statement(item: ast.stmt, index: int, ran: int) -> bool:
    """Say whether a statement makes several names, sits in a block, or calls something after the file has done something."""
    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return False
    targets = item.targets if isinstance(item, ast.Assign) else [getattr(item, "target", None)]
    if not isinstance(item, (ast.Assign, ast.AnnAssign)) or len(targets) > 1 or not isinstance(targets[0], ast.Name):
        return True
    return index > ran and any(isinstance(inner, ast.Call) for inner in ast.walk(item))


def _keep_users(state: SharedState) -> None:
    """Keep everything that uses something kept, until nothing that moves needs the old file."""
    waiting = True
    while waiting:
        waiting = [name for name in state.want - set(state.stuck) if dependencies(state, name) & set(state.stuck)]
        for name in waiting:
            state.stuck[name] = ["follows", *sorted(dependencies(state, name) & set(state.stuck))]


def _size(state: SharedState, name: str) -> int:
    return sum(span(state.body[index]) for index in state.stmts_of.get(name, [state.defined[name]]))


def _write_module(state: SharedState, module: dict) -> None:
    """Write one new module with a one-line docstring, the imports it needs and its definitions in their old order."""
    _, indices, needed = module_contents(state, module)
    imports, type_imports, test = module_imports(state, needed)
    top = code_root(state.repo, state.orig)[1].split(".")[0]
    text = f'"""{textwrap.fill(_doc(module["doc"], module["module"]), state.style.width - 3)}"""\n\n' + ("from __future__ import annotations\n\n" if state.future else "")
    text += sectioned(imports + sibling_imports(state, module, needed), top, state.style)
    if type_imports:
        inner = sectioned(type_imports, top, state.style).rstrip("\n").split("\n")
        text += f"\nif {ast.unparse(test)}:\n" + "".join(f"    {line}\n" if line else "\n" for line in inner)
    output = text.rstrip("\n") + "\n\n" + _joined(state, indices)
    (state.repo / state.pkg_dir / f"{module['module']}.py").write_text(output, encoding="utf-8")
    module["lines"] = output.count("\n")


def _doc(said: str, name: str) -> str:
    """One line for the docstring, safe to put between triple quotes."""
    plain = " ".join(said.replace("\\", " ").replace('"', "'").split())
    return plain or f"Holds {name.replace('_', ' ')}."


def _joined(state: SharedState, indices: list[int]) -> str:
    """The definitions with two blank lines around functions and classes, and values kept in their runs."""
    plain = (ast.Assign, ast.AnnAssign)
    out, before = "", None
    for index in indices:
        item = state.body[index]
        close = isinstance(item, plain) and isinstance(before, plain)
        out += ("" if close else "\n" if before is None and isinstance(item, plain) else "\n" if before is None else "\n\n")
        out += statement_text(state, index)
        before = item
    return out.lstrip("\n") if indices and isinstance(state.body[indices[0]], plain) else "\n" + out.lstrip("\n")


def _original(state: SharedState) -> tuple[str, set[str]]:
    """The old file without what moved, and the names nothing here reads from it any more."""
    cut = moved_line_numbers(state)
    left = "".join(line for index, line in enumerate(state.lines) if index not in cut)
    uses = used_names(ast.parse(left))
    reached = {item.attr for item in ast.walk(state.tree) if isinstance(item, ast.Attribute)}  # a file can reach into itself
    keep = _asked_for(state) | reached | {name for name in state.move if not name.startswith("_")}
    lines = {index: line for index, line in enumerate(state.lines) if index not in cut}
    for module in sorted(state.mods, key=lambda item: item["module"], reverse=True):
        place = _place(state, module["module"])
        lines[place] = _back(state, module, uses, keep) + lines.get(place, "")
    output = re.sub(r"\n{4,}", "\n\n\n", "".join(lines[index] for index in sorted(lines)))
    report = {"kept_imports": [], "removed_imports": []}
    output = tidy_imports(state.text, output, report, state.style, keep)
    now = _top_names(output)
    gone = {name for name in _top_names(state.text) - now if not name.startswith("__")}
    return output.rstrip("\n") + "\n", gone


def _top_names(text: str) -> set[str]:
    return set().union(*(bound_names(item) for item in ast.parse(text).body))


def _back(state: SharedState, module: dict, uses: set[str], keep: set[str]) -> str:
    """Import what the old file still uses from a new module, and what others import from the old file."""
    source = f"from {state.start}{module['module']}"
    order = sorted(module["names"], key=member_order)
    names = [name for name in order if name in uses or name in keep]
    if set(names) <= uses:
        return wrap_import(f"{source} import {', '.join(names)}", state.style) + "\n" if names else ""
    return marked_import(source, names, style=state.style) + "\n"


def _place(state: SharedState, module: str) -> int:
    """The line a new import goes above, in order among the imports the file opens with."""
    opening = _opening_imports(state.body)
    top = state.start.split(".")[0]
    later = [item for item in opening if _from_own(item, top) and (item.module or "") > f"{state.start}{module}".lstrip(".")]
    if later:
        return later[0].lineno - 1
    return (opening or [item for item in state.body[:1] if _is_text(item)] or [ast.Pass(end_lineno=0)])[-1].end_lineno


def _opening_imports(body: list[ast.stmt]) -> list[ast.stmt]:
    """The imports before anything else, past the docstring."""
    found = []
    for item in body[1:] if body and _is_text(body[0]) else body:
        if not isinstance(item, (ast.Import, ast.ImportFrom)):
            break
        found.append(item)
    return found


def _is_text(item: ast.stmt) -> bool:
    return isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant)


def _from_own(item: ast.stmt, top: str) -> bool:
    """Say whether an import reads the file's own package, spelled the way the new one will be."""
    return isinstance(item, ast.ImportFrom) and ((item.module or "").split(".")[0] == top if top else item.level == 1)


def _asked_for(state: SharedState) -> set[str]:
    """Names of this file that other code in the project, tests included, may read from it."""
    names = set(state.defined) | set(state.import_of)
    if Path(state.orig).name == "__init__.py":
        return names
    found: set[str] = set()
    here = state.repo / state.orig
    for path in {*code_root(state.repo, state.orig)[0].rglob("*.py"), *test_files(here)} - {here}:
        text = path.read_text(encoding="utf-8", errors="replace")
        if state.orig_mod in text:
            found |= names & _read_from(text, state.orig_mod, names)
    settings = [path for path in (state.repo / "pyproject.toml", state.repo / "setup.cfg", state.repo / "setup.py") if path.is_file()]
    dotted = re.escape(code_root(state.repo, state.orig)[1])
    return found | {name for path in settings for name in re.findall(rf"{dotted}[:.](\w+)", path.read_text(encoding="utf-8"))}


def _read_from(text: str, module: str, names: set[str]) -> set[str]:
    """Every name one file may read from *module*, through an import, the module itself or a string."""
    try:
        items = list(ast.walk(ast.parse(text)))
    except SyntaxError:
        return names  # it can't be read here, so nothing is ruled out
    strings = [item.value for item in items if isinstance(item, ast.Constant) and isinstance(item.value, str)]
    aliases = {alias.asname or alias.name for item in items if isinstance(item, (ast.Import, ast.ImportFrom))
               for alias in item.names if alias.name.split(".")[-1] == module}
    found = {alias.name for item in items if isinstance(item, ast.ImportFrom) and (item.module or "").split(".")[-1] == module
             for alias in item.names}
    found |= {item.attr for item in items if isinstance(item, ast.Attribute) and ast.unparse(item.value) in aliases}
    if aliases or any(module in value for value in strings):
        found |= {word for value in strings for word in re.findall(r"\w+", value)}
    return names if "*" in found else found
