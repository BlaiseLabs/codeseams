"""Cut statement text out of a file and put new import lines into one, leaving the rest as it was."""

from __future__ import annotations

from collections.abc import Sequence

import libcst as cst


def statement_text(module: cst.Module, statement: cst.CSTNode) -> str:
    """Return a statement's exact source with the comments above it and without the blank lines above them."""
    lines = module.code_for_node(statement).splitlines(keepends=True)
    while lines and not lines[0].strip():
        lines.pop(0)
    return "".join(lines)


def is_import(statement: cst.CSTNode) -> bool:
    """Say whether a top-level statement is a line of imports."""
    return isinstance(statement, cst.SimpleStatementLine) and all(
        isinstance(small, (cst.Import, cst.ImportFrom)) for small in statement.body)


def _is_docstring(statement: cst.CSTNode) -> bool:
    """Say whether a statement is a bare string, as a module docstring is."""
    return (isinstance(statement, cst.SimpleStatementLine) and len(statement.body) == 1
            and isinstance(statement.body[0], cst.Expr)
            and isinstance(statement.body[0].value, (cst.SimpleString, cst.ConcatenatedString)))


def _is_future(statement: cst.CSTNode) -> bool:
    """Say whether a statement is a from __future__ import."""
    return isinstance(statement, cst.SimpleStatementLine) and any(
        isinstance(small, cst.ImportFrom) and isinstance(small.module, cst.Name) and small.module.value == "__future__"
        for small in statement.body)


def insert_imports(body: list[cst.BaseStatement], texts: list[str]) -> list[cst.BaseStatement]:
    """Put import lines after the docstring and the leading imports of a module body."""
    if not texts:
        return list(body)
    index = 0
    for position, statement in enumerate(body):
        if is_import(statement) or (position == 0 and _is_docstring(statement)):
            index = position + 1
            continue
        break
    new = [cst.parse_statement(text) for text in texts]
    if index and (not is_import(body[index - 1]) or _is_future(body[index - 1])):
        new[0] = new[0].with_changes(leading_lines=[cst.EmptyLine()])
    after = list(body[index:])
    if after and not is_import(after[0]) and not after[0].leading_lines:
        after[0] = after[0].with_changes(leading_lines=[cst.EmptyLine(), cst.EmptyLine()])
    return [*body[:index], *new, *after]


def joined_lines(carried: list[cst.EmptyLine], own: Sequence[cst.EmptyLine]) -> list[cst.EmptyLine]:
    """Put a removed statement's leading lines above the next one, keeping at most two blank lines in a row.

    A comment that sat right above the removed line stays right above the next one.
    """
    own = list(own)
    if carried and carried[-1].comment is not None:
        while own and own[0].comment is None:
            own.pop(0)
    result: list[cst.EmptyLine] = []
    for line in [*carried, *own]:
        if line.comment is None and len(result) >= 2 and all(item.comment is None for item in result[-2:]):
            continue
        result.append(line)
    return result
