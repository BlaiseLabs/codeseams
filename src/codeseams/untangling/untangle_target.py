"""Find the one function seams untangle splits, and put a proposed rewrite in its place in the file text."""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass
from pathlib import Path

from codeseams.source_files import is_js, is_test_path, source_paths
from codeseams.untangling.untangle_measure import Measure, NotParsed, measure


class TargetError(Exception):
    """The function to untangle cannot be found, so nothing is asked or changed."""


@dataclass(frozen=True)
class Target:
    """The function to split, the file that holds it and that file's text as it was before the run."""

    path: str
    name: str
    text: str
    found: Measure

    @property
    def shown(self) -> str:
        """Name the function as the structure facts do, such as src/app.py:parse_args."""
        return f"{self.path}:{self.name}"

    def source(self) -> str:
        """Return the function's own lines, decorators included."""
        return "".join(self.text.splitlines(keepends=True)[self.found.start - 1:self.found.end])

    def splice(self, code: str) -> tuple[str, range]:
        """Return the file text with *code* in place of the function, and the line numbers *code* now fills.

        The code is indented like the function it replaces and written with the file's line endings.
        """
        lines = self.text.splitlines(keepends=True)
        start, end = self.found.start, self.found.end
        indent = re.match(r"[ \t]*", lines[start - 1]).group(0)
        newline = "\r\n" if "\r\n" in self.text else "\n"
        body = textwrap.indent(textwrap.dedent(code.replace("\r\n", "\n")).strip("\n"), indent)
        new = [line + newline for line in body.split("\n")]
        return "".join(lines[:start - 1] + new + lines[end:]), range(start, start + len(new))


def find_target(root: Path, wanted: str, settings: object) -> Target:
    """Find FILE:NAME, or a bare NAME in exactly one source file. Node starts only for a JS or TS file."""
    file_part, _, name = wanted.rpartition(":")
    if file_part:
        return _in_file(root, file_part, name)
    paths = [path for path in source_paths(root, settings) if not is_test_path(path.relative_to(root))]
    holders = _holders(root, [path for path in paths if not is_js(path)], name)
    if not holders:  # JS and TS files are read only when no Python file holds the name.
        holders = _holders(root, [path for path in paths if is_js(path)], name)
    if len(holders) == 1:
        return holders[0]
    if not holders:
        raise TargetError(f"No function named {name} was found. Name it as FILE:NAME, such as src/app.py:{name}.")
    places = ", ".join(holder.shown for holder in holders)
    raise TargetError(f"{len(holders)} functions are named {name}, in {places}. Name one as FILE:NAME.")


def _holders(root: Path, paths: list[Path], name: str) -> list[Target]:
    """Return the function called *name* in each file that has one, leaving out files that do not parse."""
    found = []
    for path in paths:
        try:
            found.append(_in_file(root, path.relative_to(root).as_posix(), name))
        except TargetError:
            continue
    return found


def _in_file(root: Path, relative: str, name: str) -> Target:
    """Find NAME in one file, by its qualified name such as Parser.read."""
    path = root / relative
    try:
        text = path.read_text(encoding="utf-8")
        found = measure(relative, text)
    except (OSError, UnicodeDecodeError) as error:
        raise TargetError(f"{relative} cannot be read. {error}") from error
    except NotParsed as error:
        raise TargetError(f"{relative} does not parse, {error}.") from error
    if name not in found:
        raise TargetError(f"{relative} has no function named {name}.")
    return Target(Path(relative).as_posix(), name, text, found[name])


def tests_mention(root: Path, settings: object, name: str) -> bool:
    """Say whether any test file names the function, the sign that a test runs it."""
    word = re.compile(rf"\b{re.escape(name.split('.')[-1])}\b")
    every = {**dict(settings.values), "include_tests": True} if hasattr(settings, "values") else {"include_tests": True}
    for path in source_paths(root, every):
        if is_test_path(path.relative_to(root)):
            try:
                if word.search(path.read_text(encoding="utf-8")):
                    return True
            except (OSError, UnicodeDecodeError):
                continue
    return False
