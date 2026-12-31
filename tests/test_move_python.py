"""Test the Python mover on small cases the apply fixture does not reach."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from codeseams.applying.apply import module_file, plan_moves
from codeseams.moves.move_files import MoveError
from codeseams.moves.move_paths import canonical_name, relative_spelling, renamed, resolve
from codeseams.moves.move_python import Move, move
from codeseams.planning.plan_check import Module


def _write(root: Path, files: dict[str, str]) -> list[str]:
    """Write files and return their paths, sorted."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return sorted(files)


def _run(root: Path, code: str) -> str:
    """Run Python code with *root* on the path and return what it prints."""
    completed = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, encoding="utf-8",
                               env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, check=False)
    assert completed.returncode == 0, completed.stderr
    return completed.stdout


def test_moving_into_an_existing_file_drops_its_import_of_the_moved_name(tmp_path: Path) -> None:
    """A file that imported the name now defines it, so its own import of the name goes."""
    files = _write(tmp_path, {
        "app/__init__.py": "",
        "app/tools.py": '"""Tools."""\n\nimport os\n\n\ndef sep():\n    return os.sep\n',
        "app/paths.py": ('"""Paths."""\n\nfrom app.tools import sep\n\n\n'
                         'def join(a, b):\n    return a + sep() + b\n'),
    })

    move(tmp_path, files, Move("paths", "Paths.", "app/paths.py", (("app/tools.py", ("sep",)),)))

    assert (tmp_path / "app/paths.py").read_text(encoding="utf-8") == (
        '"""Paths."""\n\nimport os\n\n\ndef join(a, b):\n    return a + sep() + b\n\n\n'
        'def sep():\n    return os.sep\n')
    assert _run(tmp_path, "from app.paths import join; from app.tools import sep; print(join('a', 'b'), sep())") \
        == f"a{os.sep}b {os.sep}\n"


def test_moving_an_alias_beside_its_target_rewrites_the_moved_use(tmp_path: Path) -> None:
    """An alias of a definition moved into this module becomes the definition's real local name."""
    files = _write(tmp_path, {
        "app/__init__.py": "",
        "app/core.py": "def check(value):\n    return value + 1\n",
        "app/main.py": "from app.core import check as schema_check\n\n\ndef run(value):\n    return schema_check(value)\n",
    })

    move(tmp_path, files, Move("checks", "Checks.", "app/checks.py",
                               (("app/core.py", ("check",)), ("app/main.py", ("run",)))))

    assert "schema_check" not in (tmp_path / "app/checks.py").read_text(encoding="utf-8")
    assert _run(tmp_path, "from app.checks import run; print(run(2))") == "3\n"


def test_code_left_behind_imports_the_moved_name_from_its_new_module(tmp_path: Path) -> None:
    """A definition that stays and calls a moved one gets an import of it."""
    files = _write(tmp_path, {
        "app/__init__.py": "",
        "app/big.py": ('"""Big."""\n\n\ndef base():\n    return 2\n\n\n'
                       'def double():\n    return base() * 2\n'),
    })

    move(tmp_path, files, Move("numbers", "Numbers.", "app/numbers.py", (("app/big.py", ("base",)),)))

    big = (tmp_path / "app/big.py").read_text(encoding="utf-8")
    assert big.startswith('"""Big."""\n\nfrom app.numbers import base\n\n\ndef double():')
    assert _run(tmp_path, "from app.big import double, base; print(double(), base())") == "4 2\n"


def test_moved_code_that_reads_dunder_name_stops_the_mover(tmp_path: Path) -> None:
    """__name__ would name the new module after the move, so the mover refuses."""
    files = _write(tmp_path, {"app/__init__.py": "",
                              "app/log.py": '"""Log."""\n\n\ndef who():\n    return __name__\n'})

    with pytest.raises(MoveError, match=r"app/log.py line 5 reads __name__"):
        move(tmp_path, files, Move("naming", "Names.", "app/naming.py", (("app/log.py", ("who",)),)))


def test_dunder_file_moves_when_the_target_sits_in_the_same_folder(tmp_path: Path) -> None:
    """__file__ names the same folder after a move beside it, so paths built from it still hold."""
    files = _write(tmp_path, {"app/__init__.py": "",
                              "app/where.py": "from pathlib import Path\n\nHERE = Path(__file__).parent\n"})

    move(tmp_path, files, Move("places", "Places.", "app/places.py", (("app/where.py", ("HERE",)),)))

    assert _run(tmp_path, "from app.places import HERE; print(HERE.name)") == "app\n"


def test_dunder_file_stops_the_mover_when_the_target_is_in_another_folder(tmp_path: Path) -> None:
    """A move to another folder would change what __file__ points at, so the mover refuses."""
    files = _write(tmp_path, {"app/__init__.py": "", "app/sub/__init__.py": "",
                              "app/where.py": "from pathlib import Path\n\nHERE = Path(__file__).parent\n"})

    with pytest.raises(MoveError, match=r"app/where.py line 3 reads __file__"):
        move(tmp_path, files, Move("places", "Places.", "app/sub/places.py", (("app/where.py", ("HERE",)),)))


def test_a_name_the_target_already_has_stops_the_mover(tmp_path: Path) -> None:
    """Two different things cannot share one name in one file."""
    files = _write(tmp_path, {"app/__init__.py": "",
                              "app/one.py": "def job():\n    return 1\n",
                              "app/two.py": "def job():\n    return 2\n"})

    with pytest.raises(MoveError, match="already has its own job"):
        move(tmp_path, files, Move("two", "Two.", "app/two.py", (("app/one.py", ("job",)),)))


def test_a_statement_binding_names_for_two_modules_stops_the_mover(tmp_path: Path) -> None:
    """a, b = 1, 2 cannot be split across files."""
    files = _write(tmp_path, {"app/__init__.py": "", "app/pair.py": "LOW, HIGH = 1, 2\n"})

    with pytest.raises(MoveError, match="binds LOW and HIGH in one statement"):
        move(tmp_path, files, Move("low", "Low.", "app/low.py", (("app/pair.py", ("LOW",)),)))


def test_dunder_names_stay_in_their_own_file() -> None:
    """__all__ is listed in a plan module but never moves."""
    moves = plan_moves([Module("api", "The API.", ("pkg/core.py::run", "pkg/__init__.py::__all__"))])

    assert moves == [Move("api", "The API.", "pkg/api.py", (("pkg/core.py", ("run",)),))]


def test_a_module_named_after_its_package_lives_in_the_package_init() -> None:
    """The module file is the package's __init__.py when the module has the package's name."""
    assert module_file(Module("models", "Models.", ("src/app/models/__init__.py::load",))) == \
        "src/app/models/__init__.py"
    assert module_file(Module("loading", "Loads.", ("src/app/models/__init__.py::load",))) == \
        "src/app/models/loading.py"


def test_two_definitions_with_one_name_in_different_modules_stop_the_plan() -> None:
    """f@3 and f@9 in one file cannot go to two modules."""
    with pytest.raises(MoveError, match="defines f more than once"):
        plan_moves([Module("one", "One.", ("a.py::f@3",)), Module("two", "Two.", ("a.py::f@9",))])


def test_module_names_and_import_spellings(tmp_path: Path) -> None:
    """Files are named the way Python imports them, and relative spellings reach the new file."""
    _write(tmp_path, {"src/shop/__init__.py": "", "src/shop/sub/__init__.py": "", "tools/run.py": ""})

    assert canonical_name(tmp_path, "src/shop/sub/big.py") == "shop.sub.big"
    assert canonical_name(tmp_path, "tools/run.py") == "tools.run"
    assert renamed("shop.big", "src/shop/big.py", "src/shop/pricing.py") == "shop.pricing"
    assert renamed("other.big", "src/shop/big.py", "src/shop/pricing.py") is None
    assert resolve("src/shop/sub/x.py", "big", 2) == "src.shop.big"
    assert relative_spelling("src/shop/sub/x.py", "src.shop.pricing") == (2, "pricing")


def test_a_string_forward_reference_to_a_name_already_moved_away_moves_as_text(tmp_path: Path) -> None:
    """bound="Client" is only text at runtime, so it moves unchanged even after Client has left the file."""
    files = _write(tmp_path, {
        "app/__init__.py": "",
        "app/client.py": ('import typing\n\n\nclass Client:\n    pass\n\n\n'
                          'T = typing.TypeVar("T", bound="Client")\n'),
    })

    move(tmp_path, files, Move("clients", "Clients.", "app/clients.py", (("app/client.py", ("Client",)),)))
    files = sorted(str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*.py"))
    move(tmp_path, files, Move("types", "Types.", "app/kinds.py", (("app/client.py", ("T",)),)))

    assert 'bound="Client"' in (tmp_path / "app/kinds.py").read_text(encoding="utf-8")
    assert _run(tmp_path, "from app.kinds import T; print(T.__name__)") == "T\n"


def test_moved_code_reading_a_name_a_try_block_imports_stops_the_mover(tmp_path: Path) -> None:
    """Which import binds chardet depends on what is installed, so the mover cannot copy one import line for it."""
    files = _write(tmp_path, {
        "app/__init__.py": "",
        "app/packages.py": ("try:\n    import chardet\nexcept ImportError:\n    import json as chardet\n\n"
                            "target = chardet.__name__\n"),
    })

    with pytest.raises(MoveError, match=r"app/packages.py line 6 reads chardet, which an import inside an if, try"):
        move(tmp_path, files, Move("names", "Names.", "app/names.py", (("app/packages.py", ("target",)),)))


def test_moved_code_that_sets_a_global_staying_behind_stops_the_mover(tmp_path: Path) -> None:
    """global cache in a moved function would set the new module's cache, not the one the old file reads."""
    files = _write(tmp_path, {
        "app/__init__.py": "",
        "app/store.py": "cache = {}\n\n\ndef reset():\n    global cache\n    cache = {}\n",
    })

    with pytest.raises(MoveError, match=r"app/store.py line 5 declares cache global, and cache stays"):
        move(tmp_path, files, Move("resets", "Resets.", "app/resets.py", (("app/store.py", ("reset",)),)))


def test_moved_code_that_reads_the_module_docstring_stops_the_mover(tmp_path: Path) -> None:
    """__doc__ means the file's own docstring, so after a move it would mean the new module's."""
    files = _write(tmp_path, {"app/__init__.py": "",
                              "app/codes.py": '"""Codes."""\n\n\ndef doc():\n    return __doc__\n'})

    with pytest.raises(MoveError, match=r"app/codes.py line 5 reads __doc__"):
        move(tmp_path, files, Move("docs", "Docs.", "app/docs.py", (("app/codes.py", ("doc",)),)))


def test_a_module_attribute_hidden_by_a_local_of_the_same_name_stops_the_mover(tmp_path: Path) -> None:
    """keys.name would become name in the new file, but the function has its own local called name."""
    files = _write(tmp_path, {
        "app/__init__.py": "",
        "app/keys.py": "def name(code):\n    return 'KEY_' + str(code)\n",
        "app/recorder.py": ("from app import keys\n\n\ndef evdev(code):\n    name = keys.name(code - 8)\n"
                            "    return name\n"),
    })

    with pytest.raises(MoveError, match=r"reads keys.name, and name is also a local name there"):
        move(tmp_path, files, Move("keys_core", "Keys.", "app/keys_core.py",
                                   (("app/keys.py", ("name",)), ("app/recorder.py", ("evdev",)))))
