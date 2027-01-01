"""Write shared modules and redirect the original module and its helpers."""
from __future__ import annotations

import ast
import re
import textwrap
from pathlib import Path

from codeseams.split.blockers import code_root
from codeseams.split.imports import import_line, marked_import, merge_imports, used_names, wrap_import
from codeseams.split.shared_choose import SharedState, stmt_uses
from codeseams.split.style import Style
from codeseams.split.tidy import tidy_import_block, tidy_imports


def write_modules(state: SharedState) -> None:
    """Write every planned module containing its imports and source statements."""
    for module in state.mods:
        _, indices, needed = module_contents(state, module)
        imports, type_imports, test = module_imports(state, needed)
        imports += sibling_imports(state, module, needed)
        output = module_text(state, module, indices, imports, type_imports, test)
        (state.repo / state.pkg_dir / f"{module['module']}.py").write_text(output)
        module["lines"] = output.count("\n")


def module_contents(state: SharedState, module: dict) -> tuple[list[str], list[int], set[str]]:
    """Return ordered names, statement indices, and used names for one module."""
    names = sorted(module["names"], key=lambda name: state.defined[name])
    indices = sorted({index for name in names for index in state.stmts_of.get(name, [state.defined[name]])})
    return names, indices, set().union(*(stmt_uses(state.body[index]) for index in indices))


def module_imports(state: SharedState, needed: set[str]) -> tuple[list[str], list[str], ast.expr | None]:
    """Build ordinary and type-only imports needed by a new shared module."""
    imports = [
        import_line(state.body[state.import_of[name]], name)
        for name in sorted(needed) if name in state.import_of
    ]
    type_imports = [
        import_line(state.tc_import_of[name][1], name)
        for name in sorted(needed) if name in state.tc_import_of and name not in state.import_of
    ]
    test = None
    if type_imports:
        test = state.body[state.tc_import_of[min(name for name in needed if name in state.tc_import_of)][0]].test
        root = ast.unparse(test).split(".")[0]
        if root in state.import_of:
            imports.append(import_line(state.body[state.import_of[root]], root))
    return imports, type_imports, test


def sibling_imports(state: SharedState, module: dict, needed: set[str]) -> list[str]:
    """Build imports from other newly-created shared modules."""
    siblings = {}
    for name in sorted(needed & state.move):
        if state.group[name] != module["module"]:
            siblings.setdefault(state.group[name], []).append(name)
    return [f"from {state.start}{group} import {', '.join(sorted(names))}" for group, names in siblings.items()]


def module_text(
    state: SharedState, module: dict, indices: list[int], imports: list[str],
    type_imports: list[str], test: ast.expr | None,
) -> str:
    """Render the complete text for one new shared module."""
    doc = module_doc(state, module)
    output = f'"""{doc}"""\n' + ("\nfrom __future__ import annotations\n\n" if state.future else "")
    output += "".join(wrap_import(item, state.style) + "\n" for item in merge_imports(imports))
    if type_imports:
        output += f"\nif {ast.unparse(test)}:\n"
        output += "".join(textwrap.indent(wrap_import(item, state.style), "    ") + "\n" for item in merge_imports(type_imports))
    output += "\n\n" + "\n\n".join(statement_text(state, index) for index in indices)
    return re.sub(r"\n{4,}", "\n\n\n", output)


def module_doc(state: SharedState, module: dict) -> str:
    """Make the explanatory docstring retained in each extracted module."""
    dotted = code_root(state.repo, state.orig)[1]
    first = textwrap.fill(module["doc"], state.style.width - 4)
    second = textwrap.fill(
        f"Moved out of {Path(state.orig).name} by Seams, unchanged, so the parts of its big classes can share them. "
        f"`from {dotted} import ...` still works.", state.style.width - 4,
    )
    return first + "\n\n" + second


def statement_text(state: SharedState, index: int) -> str:
    """Return a source statement with its immediately preceding comments."""
    stmt = state.body[index]
    start = min([stmt.lineno] + [decorator.lineno for decorator in getattr(stmt, "decorator_list", [])]) - 1
    while start > 0 and state.lines[start - 1].strip().startswith("#"):
        start -= 1
    return "".join(state.lines[start:stmt.end_lineno]).rstrip("\n") + "\n"


def rewrite_original(state: SharedState) -> str:
    """Remove moved statements and add imports which re-export them."""
    cut = moved_line_numbers(state)
    helpers = helper_import_lines(state, cut)
    back = reexport_lines(state)
    last = last_import_line(state)
    output = insert_original_imports(state, cut, last, back + helpers)
    report = {"file": state.orig, "parts": [{"imports_from_original": []}], "kept_imports": [], "removed_imports": []}
    output = mark_reexports(output, state.move, state.style)
    output = tidy_imports(state.text, output, report, state.style)
    output = mark_reexports(tidy_import_block(output, state.style), state.move, state.style)
    (state.repo / state.orig).write_text(output)
    return output


def moved_line_numbers(state: SharedState) -> set[int]:
    """Return zero-based original-file lines occupied by moved statements."""
    cut = set()
    for name in state.move:
        for index in state.stmts_of.get(name, [state.defined[name]]):
            stmt = state.body[index]
            start = min([stmt.lineno] + [item.lineno for item in getattr(stmt, "decorator_list", [])]) - 1
            while start > 0 and state.lines[start - 1].strip().startswith("#"):
                start -= 1
            cut |= set(range(start, stmt.end_lineno))
    return cut


def helper_import_lines(state: SharedState, cut: set[int]) -> list[str]:
    """Move helper imports upward when no remaining original-file loop exists."""
    lines = []
    loop_left = sorted(state.want - state.move)
    for _, stmt in enumerate(state.body):
        if loop_left or state.through_orig:
            break
        if is_helper_import(state, stmt):
            cut |= set(range(stmt.lineno - 1, stmt.end_lineno))
            lines.append(f"from .{stmt.module} import {', '.join(alias.name for alias in stmt.names)}")
    return lines


def is_helper_import(state: SharedState, stmt: ast.stmt) -> bool:
    """Say whether an import loads one of the split helper modules."""
    return isinstance(stmt, ast.ImportFrom) and stmt.level == 1 and f"{state.pkg_dir}/{stmt.module}.py" in state.helpers


def reexport_lines(state: SharedState) -> list[str]:
    """Build explicit original-module imports for all moved names."""
    return [
        f"from .{module['module']} import "
        f"{', '.join(f'{name} as {name}' for name in sorted(module['names'], key=str.lower))}"
        for module in state.mods
    ]


def last_import_line(state: SharedState) -> int:
    """Find the last top-level import before the first definition."""
    return max(
        state.body[index].end_lineno for index in state.imports_idx
        if state.body[index].col_offset == 0 and state.body[index].lineno < min(state.defined.values()) + 1
    )


def insert_original_imports(state: SharedState, cut: set[int], last: int, imports: list[str]) -> str:
    """Drop cut lines and place new imports after the original import block."""
    lines = []
    for index, line in enumerate(state.lines):
        if index in cut:
            continue
        lines.append(line)
        if index == last - 1:
            lines.append("".join(wrap_import(item, state.style) + "\n" for item in imports))
    return re.sub(r"\n{4,}", "\n\n\n", "".join(lines))


def rewrite_helpers(state: SharedState) -> None:
    """Replace helper imports from the original with imports from shared modules."""
    for helper in state.helpers:
        rewrite_helper(state, state.repo / helper)


def rewrite_helper(state: SharedState, path: Path) -> None:
    """Rewrite all original-module imports in one helper file."""
    text = path.read_text()
    lines = text.splitlines(keepends=True)
    for stmt in [item for item in ast.walk(ast.parse(text)) if isinstance(item, ast.ImportFrom)]:
        if stmt.level == 1 and stmt.module == state.orig_mod:
            replace_helper_import(state, lines, stmt)
    path.write_text("".join(lines))


def replace_helper_import(state: SharedState, lines: list[str], stmt: ast.ImportFrom) -> None:
    """Replace one helper import statement while retaining its indentation."""
    keep = [alias.name for alias in stmt.names if alias.name not in state.move]
    moved = {}
    for alias in stmt.names:
        if alias.name in state.move:
            moved.setdefault(state.group[alias.name], []).append(alias.name)
    indent = " " * stmt.col_offset
    replacement = [f"from .{state.orig_mod} import {', '.join(keep)}"] if keep else []
    replacement += [f"from .{group} import {', '.join(sorted(names, key=str.lower))}" for group, names in moved.items()]
    lines[stmt.lineno - 1] = "".join(textwrap.indent(wrap_import(item, state.style), indent) + "\n" for item in replacement)
    for index in range(stmt.lineno, stmt.end_lineno):
        lines[index] = ""


def mark_reexports(text: str, moved: set[str], style: Style | None = None) -> str:
    """Mark imports retained only to re-export moved names to old callers."""
    tree = ast.parse(text)
    body = [item for item in tree.body if not isinstance(item, (ast.Import, ast.ImportFrom))]
    used = used_names(ast.Module(body=body, type_ignores=[]))
    lines = text.splitlines(keepends=True)
    imports = [item for item in tree.body if isinstance(item, ast.ImportFrom) and item.level == 1]
    for stmt in sorted(imports, key=lambda item: -item.lineno):
        replace_reexport_import(lines, stmt, moved, used, style)
    return "".join(lines)


def replace_reexport_import(
    lines: list[str], stmt: ast.ImportFrom, moved: set[str], used: set[str], style: Style | None,
) -> None:
    """Split used imports from deliberately unused re-export imports."""
    names = [alias.name for alias in stmt.names]
    if not set(names) <= moved:
        return
    active, inactive = [name for name in names if name in used], [name for name in names if name not in used]
    if not inactive:
        return
    active_line = f"from .{stmt.module} import {', '.join(f'{name} as {name}' for name in active)}"
    output = wrap_import(active_line, style) + "\n" if active else ""
    output += marked_import(f"from .{stmt.module}", [f"{name} as {name}" for name in inactive]) + "\n"
    lines[stmt.lineno - 1:stmt.end_lineno] = [output]
