"""Keep old imports of moved names working by having the old file look them up in their new module."""

from __future__ import annotations

import libcst as cst

from codeseams.moves.move_files import MoveError, bound_names

NAME = "_MOVED"
COMMENT = "# Names that moved to other modules. Old imports still find them here."
LOOKUP = (
    "def __getattr__(name):\n"
    '    """Return a name that moved to another module, so old imports keep working."""\n'
    f"    if name not in {NAME}:\n"
    '        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")\n'
    "    import importlib\n"
    "\n"
    f"    return getattr(importlib.import_module({NAME}[name]), name)\n"
)


def with_lazy_names(path: str, body: list[cst.BaseStatement], entries: dict[str, str]) -> list[cst.BaseStatement]:
    """Add names and their new modules to the file's lookup table, adding the table and lookup when missing.

    The lookup runs only when a name is asked for, so the old file never imports the new one at start. That keeps
    import order safe even while the two files still import each other part way through an apply.
    """
    table = _index(body, lambda statement: NAME in bound_names(statement))
    lookup = _index(body, lambda statement: "__getattr__" in bound_names(statement))
    if table is None and lookup is None:
        return _appended(body, entries)
    if table is None or lookup is None:
        raise MoveError(f"{path} already defines {NAME if table is not None else '__getattr__'} itself, so the mover "
                        "cannot keep old imports of the moved names working there.")
    merged = {**_read_table(path, body[table]), **entries}
    replaced = _table_statement(merged).with_changes(leading_lines=body[table].leading_lines)
    return [*body[:table], replaced, *body[table + 1:]]


def _index(body: list[cst.BaseStatement], test) -> int | None:
    """Return the index of the first statement that passes a test."""
    return next((index for index, statement in enumerate(body) if test(statement)), None)


def _table_text(entries: dict[str, str]) -> str:
    """Write the lookup table with one sorted entry per line."""
    rows = "".join(f'    "{name}": "{module}",\n' for name, module in sorted(entries.items()))
    return f"{NAME} = {{\n{rows}}}\n"


def _table_statement(entries: dict[str, str]) -> cst.BaseStatement:
    """Parse the lookup table as one statement."""
    return cst.parse_statement(_table_text(entries))


def _read_table(path: str, statement: cst.BaseStatement) -> dict[str, str]:
    """Read the existing lookup table, which must be a plain dict of strings."""
    value = statement.body[0].value if isinstance(statement, cst.SimpleStatementLine) else None
    if not isinstance(value, cst.Dict):
        raise MoveError(f"{path} has a {NAME} that is not a plain table, so the mover cannot add to it.")
    result = {}
    for element in value.elements:
        key = getattr(element, "key", None)
        item = getattr(element, "value", None)
        if not isinstance(key, cst.SimpleString) or not isinstance(item, cst.SimpleString):
            raise MoveError(f"{path} has a {NAME} that is not a plain table, so the mover cannot add to it.")
        result[key.evaluated_value] = item.evaluated_value
    return result


def _appended(body: list[cst.BaseStatement], entries: dict[str, str]) -> list[cst.BaseStatement]:
    """Append the comment, the table and the lookup function at the end of a body."""
    block = list(cst.parse_module(f"pass\n\n\n{COMMENT}\n{_table_text(entries)}\n\n{LOOKUP}").body[1:])
    if not body:
        first = block[0]
        block[0] = first.with_changes(leading_lines=[line for line in first.leading_lines if line.comment])
    return [*body, *block]
