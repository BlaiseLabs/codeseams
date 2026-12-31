"""Runtime proof that each explicitly forced split edit preserves behaviour."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from codeseams.split.python_split import split_all
from codeseams.split.tidy import export_swapped


def _package(tmp_path: Path, source: str, test: str = "") -> Path:
    """Write a tiny importable package, including a test when patch detection needs one."""
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "core.py").write_text(source)
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'fixture'\nversion = '0'\n")
    if test:
        tests = tmp_path / "tests"
        tests.mkdir()
        (tests / "test_core.py").write_text(test)
    return tmp_path


def _split_and_run(tmp_path: Path, source: str, level: str, statement: str, test: str = "") -> None:
    """Split one method, then prove its forced source runs in a new Python process."""
    repo = _package(tmp_path, source, test)
    split_all(
        repo,
        [{
            "file": "pkg/core.py",
            "class": "Thing",
            "force": [level],
            "parts": [{"module": "pkg/helper.py", "name": "ThingHelper", "methods": ["method"]}],
        }],
    )
    environment = {**os.environ, "PYTHONPATH": str(repo)}
    ran = subprocess.run(
        [sys.executable, "-c", statement],
        cwd=repo,
        env=environment,
        text=True,
        capture_output=True,
        check=True,
    )
    assert ran.stdout == "7\n"


def test_forced_hands_self_edit_runs_after_the_split(tmp_path: Path) -> None:
    """cast(Class, self) is type-only and leaves the value passed to sink unchanged."""
    _split_and_run(
        tmp_path,
        """\
def sink(item):
    return item.value
class Thing:
    value = 7
    def method(self):
        return sink(self)
    def stays(self):
        return None
""",
        "hands_self",
        "from pkg.core import Thing; print(Thing().method())",
    )


def test_forced_swapped_edit_reads_the_original_module(tmp_path: Path) -> None:
    """The helper follows a runtime replacement made on core.value."""
    _split_and_run(
        tmp_path,
        """\
value = 1
class Thing:
    def method(self):
        return value
    def stays(self):
        return None
""",
        "swapped",
        "import pkg.core as core; from pkg.core import Thing; core.value = 7; print(Thing().method())",
        'from unittest.mock import patch\nimport pkg.core as core\nwith patch.object(core, "value", 7): pass\n',
    )


def test_forced_private_edit_uses_the_original_mangled_attribute(tmp_path: Path) -> None:
    """The helper spells Thing's private storage name exactly as Python stores it."""
    _split_and_run(
        tmp_path,
        """\
class Thing:
    __value = 7
    def method(self):
        return self.__value
    def stays(self):
        return None
""",
        "private",
        "from pkg.core import Thing; print(Thing().method())",
    )


def test_forced_own_file_edit_reads_and_writes_the_original_module(tmp_path: Path) -> None:
    """A moved global statement updates core.value rather than helper.value."""
    _split_and_run(
        tmp_path,
        """\
value = 6
class Thing:
    def method(self):
        global value
        value += 1
        return value
    def stays(self):
        return None
""",
        "own_file",
        "from pkg.core import Thing; print(Thing().method())",
    )


def test_a_swapped_name_imported_below_other_code_leaves_that_code_alone() -> None:
    """The line that names it goes below its import, so it never lands on, or runs before, a line that isn't its own."""
    text = "import os\nLIMIT = 1\nfrom json import (\n    dumps as write,\n    loads,\n)\nDONE = write(LIMIT)\n"

    new = export_swapped(text, ["write"], {"file": "core.py"})

    assert "LIMIT = 1\n" in new and "from json import loads\n" in new
    found: dict[str, object] = {}
    exec(new, found)  # noqa: S102 - the text above, rewritten
    assert found["DONE"] == "1"
