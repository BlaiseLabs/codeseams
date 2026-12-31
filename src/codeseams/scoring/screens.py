"""Count reading the way a person does it, one screen of code at a time, so few big files and many small ones compare fairly.

With one huge file the right file is always the first guess, and the work is all in the scrolling. With many files a
wrong guess is likelier, but a small wrong file is quick to rule out. Counting files favours the first and counting whole
files favours the second. A screen counts both kinds of work the same. Two readers bound the answer. The quick one rules
out a wrong file from its first screen. The careful one reads it to the end. Both read the right file from the top
until the answer is on screen.
"""

from __future__ import annotations

import ast
import functools
import math
from typing import Any

from codeseams.scoring.score_sources import SourceFile

SCREEN_LINES = 50  # about what an editor shows at once
PATIENCE = 10  # screens, a few minutes of reading. Counting who is done by then counts a miss too, which a mean can't.


def screens_read(
    question: dict[str, Any], ranked: list[str], files: list[SourceFile], screen: int = SCREEN_LINES,
) -> dict[str, int]:
    """Return the screens a quick and a careful reader see before the answer. A miss costs every screen of the project."""
    sizes = {file.path: file for file in files}
    answer = sizes[question["answer_file"]]
    if answer.path not in ranked:
        everything = math.ceil(sum(file.lines for file in files) / screen)
        return {"screens_quick": everything, "screens_careful": everything}
    wrong = ranked[:ranked.index(answer.path)]
    inside = math.ceil(max(1, line_of(answer, str(question.get("definition", "")))) / screen)
    return {"screens_quick": len(wrong) + inside,
            "screens_careful": sum(max(1, math.ceil(sizes[path].lines / screen)) for path in wrong) + inside}


def line_of(file: SourceFile, definition: str) -> int:
    """Return the 1-based line where a definition starts, the whole file when it can't be found.

    `Class.method` finds the method, also when a split moved it to a class with another name.
    """
    places = dict(file.places) if file.places else _python_places(file.text)
    if definition in places:
        return places[definition]
    method = definition.rpartition(".")[2]
    found = [line for name, line in places.items() if "." in name and name.rpartition(".")[2] == method] if "." in definition else []
    return min(found, default=file.lines)


@functools.lru_cache(maxsize=4096)
def _python_places(text: str) -> dict[str, int]:
    """Map every top-level name, and every method as Class.method, to the line it starts on."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {}
    places: dict[str, int] = {}
    for name, line in (place for node in tree.body for place in _places_of(node)):
        places.setdefault(name, line)
    return places


def _places_of(node: ast.stmt) -> list[tuple[str, int]]:
    """List the names one top-level statement makes, with the line each starts on."""
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    if isinstance(node, functions):
        return [(node.name, node.lineno)]
    if isinstance(node, ast.ClassDef):
        methods = [item for item in node.body if isinstance(item, functions)]
        return [(node.name, node.lineno), *((f"{node.name}.{item.name}", item.lineno) for item in methods)]
    targets = getattr(node, "targets", [getattr(node, "target", None)])
    return [(target.id, node.lineno) for target in targets if isinstance(target, ast.Name)]
