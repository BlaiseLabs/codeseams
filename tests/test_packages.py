"""Test that seams packages finds Python modules that could stand alone, and the ones too thin to be worth it."""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.package_map.package_text import code_lines, shorten, written_use


def _public(*names: str) -> str:
    """Write one small public function per name. Each holds 2 code lines, a docstring line and a comment."""
    return "".join(f'def {name}(value):\n    """Return the value."""\n    # Plain.\n    return value\n\n\n'
                   for name in names)


def _filler(lines: int) -> str:
    """Write a private table that holds exactly *lines* code lines, between blank and comment lines."""
    rows = "".join("    1,\n\n    # row\n" for _ in range(lines - 2))
    return f"_TABLE = [\n{rows}]\n"


LONG_LINE = "Clean up text for display " + "and keep it readable " * 7

SHOP = {
    "pyproject.toml": "[project]\nname = 'shop'\n",
    "src/shop/__init__.py": '"""A small shop."""\n',
    # 3 public names over 60 lines. A candidate with 1 movable test.
    "src/shop/money.py": ('"""Convert and format money amounts.\n\nMore words.\n"""\n\nfrom __future__ import annotations\n\n'
                          "import decimal\nimport re\n\nCURRENCY = 'EUR'\n\n\n"
                          + _public("format_price", "parse_price", "_round") + _filler(50)),
    # A directory module. Its own test does not count as lines. Its long docstring line is cut to 120.
    "src/shop/textkit/__init__.py": f'"""{LONG_LINE}"""\n\nfrom .clean import slugify\n',
    "src/shop/textkit/clean.py": "import unicodedata\n\nimport yaml\n\n\n" + _public("slugify") + _filler(50),
    "src/shop/textkit/test_clean.py": "from shop.textkit.clean import slugify\n\n\ndef test_slug():\n"
                                      "    assert slugify('a') == 'a'\n" + "    assert True\n" * 80,
    # Exactly 5 names over 50 lines. A candidate, described by its leading comment.
    "src/shop/exact.py": ("#!/usr/bin/env python\n# -*- coding: utf-8 -*-\n# Copyright 2026 Shop people.\n\n"
                          "# Round prices to the nearest cent.\n\n" + _public("e1", "e2", "e3", "e4", "e5")
                          + _filler(40)),
    # 1 name, 52 lines, no docstring and no comment.
    "src/shop/nodoc.py": _public("area") + _filler(50),
    # 6 names over 55 lines. Too thin, used most by cart.
    "src/shop/thin.py": '"""Thin."""\n' + _public("t1", "t2", "t3", "t4", "t5", "t6") + _filler(43),
    # 6 names over 55 lines, 3 used by cart and 3 by orders. The tie goes to the first path.
    "src/shop/tied.py": '"""Tied."""\n' + _public("u1", "u2", "u3", "u4", "u5", "u6") + _filler(43),
    # 1 name over 49 lines is too small to list.
    "src/shop/small.py": '"""Small."""\n' + _public("tiny") + _filler(47),
    # No outside caller, so it is not listed.
    "src/shop/unused.py": '"""Unused."""\n' + _public("lonely") + _filler(60),
    # Imports another module of the repository inside a function, or only for type checking.
    "src/shop/relative.py": ('"""Relative."""\n\ndef total():\n    from .money import CURRENCY\n    return CURRENCY\n\n'
                             + _filler(60)),
    "src/shop/typed.py": ('"""Typed."""\nfrom typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n'
                          "    from shop.cart import Cart\n\n\ndef make():\n    return 1\n\n" + _filler(60)),
    "src/shop/cart.py": ('"""Cart."""\nimport shop.textkit as tk\nfrom shop.money import format_price, parse_price\n'
                         "from shop.exact import e1, e2, e3, e4, e5\nfrom shop.thin import t1, t2, t3, t4\n"
                         "from shop.tied import u1, u2, u3\nfrom shop.small import tiny\nfrom shop import typed, relative\n\n"
                         "class Cart:\n    pass\n\n\ndef label(text):\n    return tk.slugify(text)\n"),
    "src/shop/orders.py": ('"""Orders."""\nfrom shop import money\nimport shop.thin as thin\n'
                           "from shop.tied import u4, u5, u6\nfrom .nodoc import area\nfrom .cart import Cart\n\n"
                           "def run():\n    return money.CURRENCY, thin.t5(), thin.t6(), Cart\n"),
    "src/shop/broken.py": '"""Broken."""\ndef oops(:\n',
    # Movable: only the module, the standard library and third-party packages.
    "tests/test_money.py": ("import decimal\n\nimport pytest\n\nfrom shop.money import format_price, _round\n\n\n"
                            "def test_price():\n    assert format_price(1) == 1\n"),
    # Not movable: it also imports a shared test helper or another module.
    "tests/test_money_helpers.py": "from shop.money import parse_price\nfrom tests.helpers import make\n",
    "tests/test_cart.py": "from shop.money import parse_price\nfrom shop.cart import Cart\n",
    "tests/helpers.py": "def make():\n    return 1\n",
    "tests/__init__.py": "",
}


def _write(root: Path, files: dict[str, str]) -> None:
    """Write a small repository."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _packages(root: Path, monkeypatch, capsys, *extra: str) -> tuple[ExitCode, str, str]:
    """Run seams packages in *root* and return the exit code, stdout and stderr."""
    monkeypatch.chdir(root)
    code = run(["packages", *extra])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _report(tmp_path: Path, monkeypatch, capsys, files: dict[str, str] = SHOP) -> dict:
    """Write a repository, run seams packages --format json and return the report."""
    _write(tmp_path, files)
    code, out, _ = _packages(tmp_path, monkeypatch, capsys, "--format", "json")
    assert code is ExitCode.CLEAN
    return json.loads(out)


def _cards(report: dict) -> dict[str, dict]:
    """Return the candidate cards by name."""
    return {card["name"]: card for card in report["candidates"]}


def test_candidates_import_no_other_repository_module(tmp_path: Path, monkeypatch, capsys) -> None:
    """Modules that import other repository modules, even inside a function or for type checking, are never listed."""
    report = _report(tmp_path, monkeypatch, capsys)
    names = [card["name"] for card in report["candidates"]]

    assert names == ["src/shop/money.py", "src/shop/textkit", "src/shop/nodoc.py", "src/shop/exact.py"]
    listed = names + [item["name"] for item in report["merge_suggestions"]]
    for module in ("src/shop/cart.py", "src/shop/orders.py", "src/shop/relative.py", "src/shop/typed.py"):
        assert module not in listed


def test_cards_list_dependencies_with_a_standard_library_label(tmp_path: Path, monkeypatch, capsys) -> None:
    """Standard library and third-party imports are allowed and listed apart. __future__ is not a dependency."""
    cards = _cards(_report(tmp_path, monkeypatch, capsys))

    assert cards["src/shop/money.py"]["dependencies"] == {"stdlib": ["decimal", "re"], "third_party": []}
    assert cards["src/shop/textkit"]["dependencies"] == {"stdlib": ["unicodedata"], "third_party": ["yaml"]}


def test_public_names_are_what_outside_code_imports(tmp_path: Path, monkeypatch, capsys) -> None:
    """from-imports, `from pkg import mod` and `import mod as m` with m.name all count. Tests do not count."""
    cards = _cards(_report(tmp_path, monkeypatch, capsys))

    assert cards["src/shop/money.py"]["public_names"] == ["CURRENCY", "format_price", "parse_price"]
    assert cards["src/shop/textkit"]["public_names"] == ["slugify"]
    assert cards["src/shop/exact.py"]["public_names"] == ["e1", "e2", "e3", "e4", "e5"]


def test_lines_leave_out_blanks_comments_docstrings_and_tests(tmp_path: Path, monkeypatch, capsys) -> None:
    """Lines count code only. A directory module sums its files without its own test files."""
    cards = _cards(_report(tmp_path, monkeypatch, capsys))

    assert cards["src/shop/money.py"]["lines"] == 60
    assert cards["src/shop/textkit"]["lines"] == 55
    assert cards["src/shop/exact.py"]["lines"] == 50
    assert cards["src/shop/nodoc.py"]["lines"] == 52


def test_exactly_one_name_per_ten_lines_is_a_candidate_and_small_modules_are_not(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """5 names over 50 lines is a candidate. A 49-line module and a module nobody calls are not listed."""
    report = _report(tmp_path, monkeypatch, capsys)
    listed = [item["name"] for item in report["candidates"] + report["merge_suggestions"]]

    assert "src/shop/exact.py" in [card["name"] for card in report["candidates"]]
    assert "src/shop/small.py" not in listed
    assert "src/shop/unused.py" not in listed


def test_thin_modules_are_merge_suggestions_with_the_module_that_uses_them_most(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """More than one name per 10 lines suggests a merge into the caller using most names, the first path on a tie."""
    report = _report(tmp_path, monkeypatch, capsys)

    assert report["merge_suggestions"] == [
        {"name": "src/shop/thin.py", "lines": 55, "public_names": ["t1", "t2", "t3", "t4", "t5", "t6"],
         "merge_into": "src/shop/cart.py", "names_used": 4},
        {"name": "src/shop/tied.py", "lines": 55, "public_names": ["u1", "u2", "u3", "u4", "u5", "u6"],
         "merge_into": "src/shop/cart.py", "names_used": 3},
    ]


def test_cards_count_movable_tests(tmp_path: Path, monkeypatch, capsys) -> None:
    """A movable test imports only the module, the standard library and third-party packages. None shows 0."""
    cards = _cards(_report(tmp_path, monkeypatch, capsys))

    assert cards["src/shop/money.py"]["tests"] == 1
    assert cards["src/shop/money.py"]["test_files"] == ["tests/test_money.py"]
    assert cards["src/shop/textkit"]["test_files"] == ["src/shop/textkit/test_clean.py"]
    assert cards["src/shop/exact.py"]["tests"] == 0


def test_a_candidate_inside_a_candidate_directory_is_not_listed_again(tmp_path: Path, monkeypatch, capsys) -> None:
    """The textkit directory covers its clean.py file."""
    names = [card["name"] for card in _report(tmp_path, monkeypatch, capsys)["candidates"]]

    assert "src/shop/textkit/clean.py" not in names


def test_use_comes_from_the_docstring_or_leading_comment(tmp_path: Path, monkeypatch, capsys) -> None:
    """The first docstring line, else the first comment that is not a shebang, encoding or license line."""
    cards = _cards(_report(tmp_path, monkeypatch, capsys))

    assert cards["src/shop/money.py"]["use"] == "Convert and format money amounts."
    assert cards["src/shop/exact.py"]["use"] == "Round prices to the nearest cent."
    assert cards["src/shop/nodoc.py"]["use"] == "no description"
    use = cards["src/shop/textkit"]["use"]
    assert len(use) == 120 and use.endswith("...") and use.startswith("Clean up text for display")


def _with_model(script: str, timeout: float | None = None) -> dict[str, str]:
    """Return the shop with a command model that runs a short Python script."""
    argv = json.dumps([sys.executable, "-c", script])
    extra = f"timeout_seconds = {timeout}\n" if timeout else ""
    return {**SHOP, "pyproject.toml": f"[project]\nname = 'shop'\n\n[tool.seams.model]\nprovider = 'command'\n"
                                      f"argv = {argv}\n{extra}"}


# Answers prose to the first question and the JSON use once the retry names the error.
_PROSE_THEN_JSON = (
    "import json, sys\nprompt = sys.stdin.read()\n"
    "retry = 'Your answer failed a check. The answer is not a JSON object.' in prompt\n"
    "asked = 'say when a developer would use the module src/shop/nodoc.py' in prompt\n"
    "print(json.dumps({'use': 'Work out the area of a room.'}) if retry and asked else 'Sure, here it is.')\n"
)


def test_the_model_writes_a_use_only_when_the_module_has_none(tmp_path: Path, monkeypatch, capsys) -> None:
    """Only the module with no docstring or comment asks the model. The run reports the call."""
    script = "import json; print(json.dumps({'use': 'Work out the area of a room.'}))"
    report = _report(tmp_path, monkeypatch, capsys, _with_model(script))
    cards = _cards(report)

    assert cards["src/shop/nodoc.py"]["use"] == "Work out the area of a room."
    assert cards["src/shop/money.py"]["use"] == "Convert and format money amounts."
    assert report["usage"]["calls"] == 1
    assert report["usage"]["cost_usd"] is None
    assert report["unusable"] == []


def test_a_bad_use_answer_is_retried_once_with_the_question_and_the_error(tmp_path: Path, monkeypatch,
                                                                         capsys) -> None:
    """Prose, then JSON once the retry holds the original question and the exact error. Both calls count."""
    report = _report(tmp_path, monkeypatch, capsys, _with_model(_PROSE_THEN_JSON))

    assert _cards(report)["src/shop/nodoc.py"]["use"] == "Work out the area of a room."
    assert report["usage"]["calls"] == 2
    assert report["unusable"] == []


def test_a_use_answer_bad_twice_gives_no_description_and_is_listed(tmp_path: Path, monkeypatch, capsys) -> None:
    """Prose twice, or two lines twice, stops after 2 calls, leaves no description and lists the last error."""
    prose = _report(tmp_path, monkeypatch, capsys, _with_model("print('one line, but not JSON')"))
    assert _cards(prose)["src/shop/nodoc.py"]["use"] == "no description"
    assert prose["usage"]["calls"] == 2
    assert prose["unusable"] == [{"id": "src/shop/nodoc.py", "error": "The answer is not a JSON object."}]

    two_lines = _report(tmp_path, monkeypatch, capsys,
                        _with_model("import json; print(json.dumps({'use': 'one\\ntwo'}))"))
    assert _cards(two_lines)["src/shop/nodoc.py"]["use"] == "no description"
    assert two_lines["unusable"] == [{"id": "src/shop/nodoc.py", "error": 'The "use" value must be one line.'}]

    empty = _report(tmp_path, monkeypatch, capsys, _with_model("print('')"))
    assert empty["unusable"] == [{"id": "src/shop/nodoc.py", "error": "The answer was empty."}]
    assert empty["usage"]["calls"] == 2


def test_the_terminal_counts_unusable_use_answers(tmp_path: Path, monkeypatch, capsys) -> None:
    """The text report says how many answers stayed unusable, with each module and its last error."""
    _write(tmp_path, _with_model("print('not JSON')"))
    code, out, _ = _packages(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    assert ("Unusable answers: 1. Each module with one shows no description.\n"
            "  src/shop/nodoc.py. The answer is not a JSON object.\n") in out
    assert "Model calls: 2." in out


def test_a_provider_error_stops_packages_with_exit_2(tmp_path: Path, monkeypatch, capsys) -> None:
    """A model that fails is never a pass. One call, no retry, nothing on stdout, and stderr names it all."""
    _write(tmp_path, _with_model("raise SystemExit(1)"))
    code, out, err = _packages(tmp_path, monkeypatch, capsys, "--format", "json")

    assert code is ExitCode.TOOL_ERROR
    assert out == ""
    assert "The plan model command/" in err
    assert "gave no answer to the request to describe src/shop/nodoc.py, a provider error." in err
    assert "Model calls: 1." in err


def test_a_timeout_stops_packages_with_exit_2(tmp_path: Path, monkeypatch, capsys) -> None:
    """A model slower than timeout_seconds stops the run after 1 call and names the question and the kind."""
    _write(tmp_path, _with_model("import time; time.sleep(5)", timeout=0.5))
    code, out, err = _packages(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.TOOL_ERROR
    assert out == ""
    assert "gave no answer to the request to describe src/shop/nodoc.py, a timeout." in err
    assert "Model calls: 1." in err


def test_json_has_no_model_calls_without_a_model(tmp_path: Path, monkeypatch, capsys) -> None:
    """With no model set the run shows 0 calls, 0 tokens and 0 cost."""
    report = _report(tmp_path, monkeypatch, capsys)

    assert report["usage"] == {"calls": 0, "input_tokens": 0, "output_tokens": 0, "tokens_estimated": False, "cost_usd": 0.0}


def test_text_output_shows_a_card_per_candidate_ordered_by_lines(tmp_path: Path, monkeypatch, capsys) -> None:
    """Terminal text shows each card's fields, largest first, then the merge suggestions."""
    _write(tmp_path, SHOP)
    code, out, _ = _packages(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    assert out.startswith("4 modules could stand alone as packages.\n")
    assert ("src/shop/money.py (60 lines)\n  Use: Convert and format money amounts.\n"
            "  Public names: CURRENCY, format_price, parse_price\n  Standard library: decimal, re\n"
            "  Third-party: none\n  Tests: 1 (tests/test_money.py)\n") in out
    assert "src/shop/exact.py (50 lines)" in out and "  Tests: 0\n" in out
    assert out.index("src/shop/money.py") < out.index("src/shop/textkit (") < out.index("src/shop/exact.py")
    assert ("  src/shop/thin.py has 55 lines and 6 public names. Merge it into src/shop/cart.py, "
            "which uses 4 of them.") in out
    assert "Model calls: 0." in out


def test_a_file_that_fails_to_parse_is_named_and_skipped(tmp_path: Path, monkeypatch, capsys) -> None:
    """The broken file is named on stderr and in the JSON skipped list. The run still exits 0."""
    _write(tmp_path, SHOP)
    code, out, err = _packages(tmp_path, monkeypatch, capsys, "--format", "json")

    assert code is ExitCode.CLEAN
    assert "Skipped src/shop/broken.py because it does not parse." in err
    assert json.loads(out)["skipped"] == ["src/shop/broken.py"]


def test_a_module_holding_a_broken_file_is_not_a_candidate(tmp_path: Path, monkeypatch, capsys) -> None:
    """A skipped file could hide an import, so its directory module is not listed."""
    files = {**SHOP, "src/shop/textkit/bad.py": "def nope(:\n"}
    names = [card["name"] for card in _report(tmp_path, monkeypatch, capsys, files)["candidates"]]

    assert "src/shop/textkit" not in names


def test_no_candidates_says_so_and_exits_0(tmp_path: Path, monkeypatch, capsys) -> None:
    """A repository where nothing could stand alone says so plainly."""
    _write(tmp_path, {"app.py": '"""App."""\nfrom lib import go\n\ngo()\n', "lib.py": '"""Lib."""\ndef go():\n    pass\n'})
    code, out, err = _packages(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    assert out.splitlines()[0] == "No module could stand alone as a package."
    assert err == ""


def test_star_imports_and_whole_module_use_count_as_names(tmp_path: Path, monkeypatch, capsys) -> None:
    """`from m import *` counts the names in __all__. `import m` used whole counts m as one name."""
    files = {
        "star.py": '"""Star."""\n__all__ = ["a", "b"]\n' + _public("a", "b", "c") + _filler(50),
        "whole.py": '"""Whole."""\n' + _public("w") + _filler(50),
        "app.py": '"""App."""\nfrom star import *\nimport whole\n\nprint(a, b, whole)\n',
    }
    cards = _cards(_report(tmp_path, monkeypatch, capsys, files))

    assert cards["star.py"]["public_names"] == ["a", "b"]
    assert cards["whole.py"]["public_names"] == ["whole"]


def test_code_lines_and_shorten_follow_the_rules() -> None:
    """Docstrings, comments and blank lines are not code. A long line is cut to exactly 120 characters."""
    text = '"""Doc.\n\nMore.\n"""\n# comment\n\nx = (\n    1,\n)\n\n\ndef f():\n    """Doc."""\n    return x\n'
    assert code_lines(text, ast.parse(text)) == 5
    assert shorten("word " * 40).endswith("...") and len(shorten("word " * 40)) == 120
    assert shorten("short") == "short"
    assert written_use("# SPDX-License-Identifier: MIT\n# Parse dates.\nx = 1\n", ast.parse("x = 1")) == "Parse dates."
