"""Splitting a long Python file of loose functions and values, with the tests left exactly as they are."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from codeseams.split.blockers import analyse
from codeseams.split.loose import loose_state, same_definitions, split_loose
from codeseams.split.reasons import SplitRefused
from codeseams.split_run.run import run_split

FILLER = "".join(f"    # step {number}\n" for number in range(40))
CODE = f'''"""Sell things."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from decimal import Decimal

RATE = 2
LIMIT = 5
count = 0


def price(item: int) -> Decimal:
    """Price one thing."""
{FILLER}    return item * RATE


def _text(item: int) -> str:
{FILLER}    return json.dumps({{"price": price(item)}})


def load(path: str) -> str:
{FILLER}    return Path(path).read_text()


def shop(path: str) -> str:
{FILLER}    return load(path) + _text(1)


def within(number: int) -> bool:
{FILLER}    return number < LIMIT


def bump() -> int:
    global count
    count += 1
    return count


def here() -> str:
    return os.path.basename(__file__)
'''
TEST = '''from shop import store


def test_shop(monkeypatch):
    monkeypatch.setattr(store, "load", lambda path: "x")
    assert store.shop("a") == 'x{"price": 2}'


def test_limit(monkeypatch):
    monkeypatch.setattr("shop.store.LIMIT", 1)
    assert not store.within(3)
'''
GROUPS = {"modules": [{"module": "prices", "doc": 'Works out "prices".', "names": ["price", "RATE"]},
                      {"module": "words", "doc": "Writes things down.", "names": ["_text"]}]}


def _project(root: Path, code: str = CODE, test: str = TEST) -> Path:
    for name, text in {"shop/__init__.py": "", "shop/store.py": code, "tests/test_store.py": test}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    for command in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "start"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *command], cwd=root, check=True)
    return root


def _answer(_: str) -> str:
    return json.dumps(GROUPS)


def test_what_the_tests_swap_stays_with_everything_that_uses_it(tmp_path: Path) -> None:
    state = loose_state(_project(tmp_path), "shop/store.py")
    assert state.move == {"price", "RATE", "_text"}
    assert {name: why[0] for name, why in state.stuck.items()} == {
        "load": "swapped", "shop": "swapped", "LIMIT": "swapped", "within": "swapped",
        "count": "own_file", "bump": "own_file", "here": "own_file"}


def test_what_uses_something_that_stays_stays_too(tmp_path: Path) -> None:
    code = CODE + "\n\ndef open_shop() -> str:\n    return shop('a')\n"
    state = loose_state(_project(tmp_path, code), "shop/store.py")
    assert state.stuck["open_shop"] == ["follows", "shop"]


def test_the_new_files_hold_the_same_code_and_never_import_the_old_one(tmp_path: Path) -> None:
    root = _project(tmp_path)
    done = split_loose(root, "shop/store.py", _answer)
    texts = {name: (root / "shop" / name).read_text(encoding="utf-8") for name in ("store.py", "prices.py", "words.py")}
    assert same_definitions(CODE, list(texts.values())) == []
    assert "store" not in texts["prices.py"] + texts["words.py"]
    assert "if TYPE_CHECKING:\n    from decimal import Decimal" in texts["prices.py"]
    assert "from .prices import price" in texts["words.py"]
    assert "from .words import _text" in texts["store.py"]
    assert "import json" not in texts["store.py"]
    assert done["moved"] == 3
    assert "RATE" not in done["gone"], "a public name can still be imported from the old file"


def test_a_lost_or_changed_definition_is_caught() -> None:
    before = "A = 1\n\n\ndef one():\n    return 1\n"
    assert same_definitions(before, ["A = 1\n", "def one():\n    return 1\n"]) == []
    assert same_definitions(before, ["A = 1\n"]) == ["one is missing or changed"]
    assert same_definitions(before, ["A = 1\n", "def one():\n    return 2\n"]) == ["one is missing or changed", "one is new"]
    assert same_definitions(before, [before, "A = 1\n"]) == ["A is there twice"]


@pytest.mark.parametrize("extra", ["from os.path import *\n", None])
def test_a_file_whose_new_neighbours_could_not_work_is_refused(tmp_path: Path, extra: str | None) -> None:
    """A star import hides where a name comes from, and outside a package a file beside it can't be imported."""
    root = _project(tmp_path, CODE if extra is None else CODE.replace("RATE = 2", f"{extra}RATE = 2"))
    if extra is None:
        (root / "shop/__init__.py").unlink()
    with pytest.raises(SplitRefused):
        split_loose(root, "shop/store.py", _answer)
    assert not (root / "shop/prices.py").exists()


def test_code_that_runs_while_the_file_loads_keeps_its_order(tmp_path: Path) -> None:
    code = "import os\n\nos.environ['SHOP'] = 'x'\nos.environ.setdefault('B', 'y')\nNAME = os.environ.get('SHOP')\nA, B = 1, 2\n\n\ndef one():\n    return 1\n"
    state = loose_state(_project(tmp_path, code, ""), "shop/store.py")
    assert state.move == {"one"}


def test_a_module_that_reads_its_own_import_keeps_it(tmp_path: Path) -> None:
    """Found on Pygments, where a module deletes its own imports through itself."""
    code = CODE.replace("RATE = 2", "RATE = 2\nimport shop.store as me\n").replace("count += 1", "count += 1\n    me.json")
    root = _project(tmp_path, code)
    split_loose(root, "shop/store.py", _answer)
    assert "import json  # noqa: F401" in (root / "shop/store.py").read_text(encoding="utf-8")


def test_a_group_that_would_be_a_long_file_itself_is_asked_about_once_more(tmp_path: Path) -> None:
    functions = "".join(f"def step_{index}():\n    return {index}\n\n\n" for index in range(900))
    names, heard = [f"step_{index}" for index in range(900)], []

    def answer(question: str) -> str:
        heard.append(question)
        cut = 900 if len(heard) == 1 else 300
        return json.dumps({"modules": [{"module": f"part_{start}", "doc": "Steps.", "names": names[start:start + cut]}
                                       for start in range(0, 900, cut)]})

    done = split_loose(_project(tmp_path, functions), "shop/store.py", answer)
    assert "part_0 came to 1,800 lines" in heard[1]
    assert [len(heard), len(done["files"])] == [2, 3]


class _Groups:
    """A model that always gives the same groups."""

    def has(self, _: str) -> bool:
        return True

    def model(self, _: str) -> object:
        return self

    def complete(self, _: list, **__: object) -> str:
        return json.dumps(GROUPS)

    def lines(self) -> list[str]:
        return []


def _long(root: Path) -> Path:
    return _project(root, CODE.replace("# step 1\n", "# step 1\n" + "    # more\n" * 300))


def test_the_command_splits_a_long_loose_file_and_its_own_tests_prove_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _long(tmp_path)
    monkeypatch.chdir(root)
    out, err = io.StringIO(), io.StringIO()
    settings = {"proof": {"test_command": f"{sys.executable} -m pytest -q -p no:cacheprovider"}}
    monkeypatch.setenv("PYTHONPATH", str(root))
    code = run_split(root, "shop/store.py", {"force": "all"}, settings, _Groups, out, err)
    assert code == 0, err.getvalue()
    assert "3 definitions moved and the rest stayed, each one the same." in out.getvalue()
    assert "pass     tests unchanged" in out.getvalue()
    assert (root / "tests/test_store.py").read_text(encoding="utf-8") == TEST


def test_force_splits_a_short_file_with_no_tests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Plain --force just forces it, and the result says no test proved it."""
    root = _project(tmp_path)
    subprocess.run(["git", "rm", "-rq", "tests"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "no tests"], cwd=root, check=True)
    monkeypatch.chdir(root)
    out, err = io.StringIO(), io.StringIO()
    assert run_split(root, "shop/store.py", {}, {}, _Groups, out, err) == 0
    assert not (root / "shop/prices.py").exists()
    assert run_split(root, "shop/store.py", {"force": "all"}, {}, _Groups, out, err) == 0, err.getvalue()
    assert (root / "shop/prices.py").exists()
    assert "no test proved this" in out.getvalue()


def test_only_a_long_file_is_recommended(tmp_path: Path) -> None:
    short = analyse(_project(tmp_path / "short", test="def test_nothing(): pass\n"), "shop/store.py")
    assert short["verdict"] == "leave"
    functions = "".join(f"def step_{index}():\n    return {index}\n\n\n" for index in range(300))
    long = analyse(_project(tmp_path / "long", functions), "shop/store.py")
    assert long["verdict"] == "split"
    untested = tmp_path / "untested"
    _project(untested, functions)
    (untested / "tests/test_store.py").unlink()
    assert analyse(untested, "shop/store.py")["verdict"] == "no_proof"
