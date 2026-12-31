"""Test that seams packages NAME proposes one package, says who it is for, and changes nothing."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from test_packages import SHOP, _with_model

from codeseams.cli import run
from codeseams.exits import ExitCode

ANSWER = ("import json, sys; prompt = sys.stdin.read(); "
          "assert 'src/shop/money.py' in prompt and 'format_price' in prompt; "
          "print(json.dumps({'purpose': 'Format money.', 'who': 'Developers building online shops.'}))")


def _shop(root: Path, files: dict[str, str], monkeypatch) -> dict[str, bytes]:
    """Write the shop, step into it and return every file's bytes."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    monkeypatch.chdir(root)
    return _bytes(root)


def _bytes(root: Path) -> dict[str, bytes]:
    """Return every file under the folder with its bytes, apart from Seams's own record of the tokens it used."""
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*")
            if path.is_file() and ".seams/local" not in path.as_posix()}


def test_the_proposal_says_what_it_is_for_and_who_it_is_for(tmp_path: Path, monkeypatch, capsys) -> None:
    """The purpose comes from the docstring and the audience from the model. No file changes."""
    before = _shop(tmp_path, _with_model(ANSWER), monkeypatch)

    assert run(["packages", "money"]) == ExitCode.CLEAN

    text = capsys.readouterr().out
    assert text.startswith("Package proposal. shop-money\n")
    assert "Purpose: Convert and format money amounts." in text
    assert "Who it's for: Developers building online shops." in text
    assert "Exports: CURRENCY, format_price, parse_price" in text
    assert "Dependencies: none" in text
    assert "Used here by: src/shop/cart.py, src/shop/orders.py" in text
    assert "Tests that cover it: tests/test_money.py" in text
    assert "seams apply --package money --no-tests-ok\n" in text
    assert _bytes(tmp_path) == before


def test_a_folder_with_its_own_tests_needs_no_option(tmp_path: Path, monkeypatch, capsys) -> None:
    """The textkit folder takes its test along, so the command leaves the option out."""
    _shop(tmp_path, {**SHOP, "pyproject.toml": "[project]\nname = 'shop'\ndependencies = ['pyyaml']\n"}, monkeypatch)

    assert run(["packages", "textkit"]) == ExitCode.CLEAN
    text = capsys.readouterr().out
    assert "seams apply --package textkit\n" in text and "--no-tests-ok" not in text


def test_json_holds_the_same_facts(tmp_path: Path, monkeypatch, capsys) -> None:
    """One call, whatever the number of candidates."""
    _shop(tmp_path, _with_model(ANSWER), monkeypatch)

    assert run(["packages", "src/shop/money.py", "--format", "json"]) == ExitCode.CLEAN

    report = json.loads(capsys.readouterr().out)
    assert report["proposal"]["who"] == "Developers building online shops."
    assert report["proposal"]["package"] == "shop-money"
    assert report["proposal"]["problem"] is None
    assert report["usage"]["calls"] == 1


def test_an_unusable_answer_never_makes_up_an_audience(tmp_path: Path, monkeypatch, capsys) -> None:
    """Prose twice leaves the audience out and says so."""
    _shop(tmp_path, _with_model("print('shops, probably')"), monkeypatch)

    assert run(["packages", "nodoc"]) == ExitCode.CLEAN

    shown = capsys.readouterr()
    assert "Purpose: no description" in shown.out
    assert "Who it's for: not worked out" in shown.out
    assert "--package nodoc --no-tests-ok" in shown.out
    assert "was not usable" in shown.err


def test_a_model_that_fails_stops_the_run(tmp_path: Path, monkeypatch, capsys) -> None:
    """A provider error is never a pass."""
    _shop(tmp_path, _with_model("import sys; sys.exit(3)"), monkeypatch)

    assert run(["packages", "money"]) == ExitCode.TOOL_ERROR
    assert capsys.readouterr().out == ""


def test_a_name_that_is_no_candidate_exits_1(tmp_path: Path, monkeypatch, capsys) -> None:
    """The message lists what could be proposed."""
    _shop(tmp_path, SHOP, monkeypatch)

    assert run(["packages", "cart"]) == ExitCode.PROBLEMS_FOUND
    assert "src/shop/money.py" in capsys.readouterr().err


def test_a_package_apply_would_refuse_says_why(tmp_path: Path, monkeypatch, capsys) -> None:
    """A taken name is reported in the proposal, with no command to run."""
    _shop(tmp_path, {**_with_model(ANSWER), "packages/shop-money/readme.txt": "taken\n"}, monkeypatch)

    assert run(["packages", "money"]) == ExitCode.CLEAN
    text = capsys.readouterr().out
    assert "Seams cannot make this package yet." in text and "already exists" in text
    assert "seams apply" not in text


def test_a_name_and_a_map_option_do_not_mix(tmp_path: Path, monkeypatch, capsys) -> None:
    """The run stops before it reads anything."""
    _shop(tmp_path, SHOP, monkeypatch)

    assert run(["packages", "money", "--map"]) == ExitCode.TOOL_ERROR


def test_the_module_runs_from_the_command_line(tmp_path: Path, monkeypatch) -> None:
    """The help names the option."""
    done = subprocess.run([sys.executable, "-m", "codeseams", "packages", "--help"], capture_output=True, text=True,
                          check=True)
    assert "who it" in " ".join(done.stdout.split())
