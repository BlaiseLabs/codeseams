"""End-to-end checks for Python class splitting."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from codeseams.split.python_split import split_all
from codeseams.split.reasons import SplitRefused
from codeseams.split_run.run import run_split


def _project(tmp_path: Path, source: str) -> Path:
    """Create an importable tiny package."""
    package = tmp_path / "pkg"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "core.py").write_text(source)
    return tmp_path


def _run(repo: Path, code: str) -> str:
    """Run split package code in a fresh interpreter and return stdout."""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo,
        env={**os.environ, "PYTHONPATH": str(repo)},
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout


def test_rebound_value_stays_without_force_and_reads_reset_value_when_forced(tmp_path: Path) -> None:
    """A reset global refuses a normal move, while own_file force follows its new value."""
    source = """\
value = 1
class Thing:
    def read(self):
        return value
    def stays(self):
        return None
def reset():
    global value
    value = 4
"""
    plan = {
        "file": "pkg/core.py",
        "class": "Thing",
        "parts": [{"module": "pkg/read.py", "name": "ThingRead", "methods": ["read"]}],
    }
    unforced = _project(tmp_path / "unforced", source)
    with pytest.raises(SplitRefused, match="value of the file that gets reset"):
        split_all(unforced, [plan])

    forced = _project(tmp_path / "forced", source)
    split_all(forced, [{**plan, "force": ["own_file"]}])
    assert _run(forced, "from pkg.core import Thing, reset; reset(); print(Thing().read())") == "4\n"


def test_subclass_and_base_split_together_keep_inherited_methods(tmp_path: Path) -> None:
    """Plans are ordered subclass-first so both resulting helper MROs remain usable."""
    repo = _project(
        tmp_path,
        """\
class Base:
    def base_value(self):
        return 3
    def base_stays(self):
        return None
class Child(Base):
    def child_value(self):
        return self.base_value() + 4
    def child_stays(self):
        return None
""",
    )
    split_all(
        repo,
        [
            {"file": "pkg/core.py", "class": "Base",
             "parts": [{"module": "pkg/base_part.py", "name": "BasePart", "methods": ["base_value"]}]},
            {"file": "pkg/core.py", "class": "Child",
             "parts": [{"module": "pkg/child_part.py", "name": "ChildPart", "methods": ["child_value"]}]},
        ],
    )
    assert _run(repo, "from pkg.core import Child; print(Child().child_value())") == "7\n"


def test_method_listed_twice_is_rejected(tmp_path: Path) -> None:
    """A plan cannot silently put one method in two helper classes."""
    repo = _project(tmp_path, "class Thing:\n    def method(self): return 1\n")
    plan = {"file": "pkg/core.py", "class": "Thing", "parts": [
        {"module": "pkg/a.py", "name": "ThingA", "methods": ["method"]},
        {"module": "pkg/b.py", "name": "ThingB", "methods": ["method"]},
    ]}
    with pytest.raises(SplitRefused, match="listed twice"):
        split_all(repo, [plan])


def test_the_command_splits_a_python_class_and_proves_it(tmp_path: Path, monkeypatch) -> None:
    body = "\n".join(f"        # step {number}" for number in range(170))
    code = "class Store:\n    def __init__(self):\n        self.items = [1, 2]\n\n" + "\n".join(
        f"    def {name}(self):\n{body}\n        return self.items[{index}]\n" for index, name in enumerate(("first", "second")))
    files = {"shop/__init__.py": "", "shop/store.py": code,
             "tests/test_store.py": "from shop.store import Store\n\n\ndef test_first():\n    assert Store().first() == 1\n"}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    for command in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "start"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *command], cwd=tmp_path, check=True)
    monkeypatch.chdir(tmp_path)

    class Groups:
        def has(self, _: str) -> bool:
            return True

        def model(self, _: str) -> object:
            return self

        def complete(self, _: list, **__: object) -> str:
            return json.dumps({"parts": [{"name": "StoreReading", "module": "store_reading", "doc": "Reads.",
                                          "methods": ["first", "second"]}], "modules": []})

        def lines(self) -> list[str]:
            return []

    out, err = io.StringIO(), io.StringIO()
    settings = {"proof": {"test_command": f"{sys.executable} -m pytest -q -p no:cacheprovider"}}
    assert run_split(tmp_path, "shop/store.py", {}, settings, Groups, out, err) == 0, err.getvalue()
    assert "class Store(StoreReading):" in (tmp_path / "shop/store.py").read_text()
    assert "pass     same code" in out.getvalue()


def test_a_long_file_of_loose_functions_is_pointed_to_seams_plan(tmp_path: Path) -> None:
    """seams split only takes classes apart in Python, so a file without any says where to go next."""
    def report(functions: int) -> str:
        source = "".join(f"def step_{index}():\n    return {index}\n\n\n" for index in range(functions))
        repo, shown = _project(tmp_path / str(functions), source), io.StringIO()
        run_split(repo, "pkg/core.py", {"report": True}, None, lambda: None, shown, io.StringIO())
        return shown.getvalue()

    assert "seams plan suggests smaller modules" in report(300)
    assert "seams plan" not in report(20)
