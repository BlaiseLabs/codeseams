"""Test seams baseline. Sorted JSON that diffs, an overwrite that exits 0, and a clean check right after."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from model_servers import FIXTURES
from test_score_names_model import _install_stub, _stub

import codeseams.js_files.js_helper
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError, find_node

BASELINE = Path(".seams/baseline.json")
LIMITS = "max_file_lines = 12\nmax_complexity = 2\nmax_function_lines = 4\n"
RULES = {"file_over_line_limit", "function_over_complexity", "function_over_line_limit", "file_without_purpose"}

# A file over the line limit, a function over each budget, a file with no purpose, and one in a folder.
PY_FILES = {
    "shop/cart.py": '"""Hold the cart."""\n\n\ndef total(items):\n    """Add the prices."""\n    sum_ = 0\n'
                    "    for item in items:\n        if item.price > 0:\n            if item.kept:\n"
                    "                sum_ += item.price\n    return sum_\n\n\ndef count(items):\n"
                    '    """Count the items."""\n    return len(items)\n',
    "shop/tax.py": "RATE = 0.2\n\n\ndef tax(amount):\n    return amount * RATE\n",
    "app.py": '"""Start the shop."""\n\nfrom shop.cart import total\n\n\ndef main():\n'
              '    """Print a total."""\n    print(total([]))\n',
}


def _seams(arguments: list[str], capsys) -> tuple[ExitCode, str, str]:
    code = run(arguments)
    out, err = capsys.readouterr()
    return code, out, err


def _baseline(capsys, *extra: str) -> bytes:
    code, _, err = _seams(["baseline", "--seed", "1", *extra], capsys)
    assert code is ExitCode.CLEAN, err
    return BASELINE.read_bytes()


@pytest.fixture
def py_repo(tmp_path: Path, monkeypatch) -> Path:
    """A small Python repo with tight limits, so every rule finds a problem."""
    _install_stub(monkeypatch)
    root = tmp_path / "py"
    for name, text in PY_FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    (root / "pyproject.toml").write_text(f"[tool.seams]\n{LIMITS}", encoding="utf-8")
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def ts_repo(tmp_path: Path, monkeypatch) -> Path:
    """The TypeScript plan fixture with tight limits. It needs Node."""
    try:
        find_node()
    except HelperError:
        pytest.skip("Node is not installed here.")
    _install_stub(monkeypatch)
    root = tmp_path / "ts"
    shutil.copytree(FIXTURES / "js_plan", root)
    (root / "seams.toml").write_text(LIMITS, encoding="utf-8")
    monkeypatch.chdir(root)
    return root


def _check_sorted_and_stable(root: Path, first: bytes, second: bytes) -> list[dict]:
    """The same bytes each run, sorted keys, problems in rule, file and symbol order, no machine detail."""
    assert first == second
    text = first.decode("utf-8")
    saved = json.loads(text)
    assert text == json.dumps(saved, indent=2, sort_keys=True) + "\n" and "\r" not in text
    found = saved["problems"]
    assert found and found == sorted(found, key=lambda item: (item["rule"], item["file"], item["symbol"]))
    assert all(set(item) == {"rule", "file", "symbol", "measure"} for item in found)
    assert all("\\" not in item["file"] and not Path(item["file"]).is_absolute() for item in found)
    assert str(root) not in text and str(Path.home()) not in text
    return found


# Criterion 1. The file is JSON sorted by rule, file and symbol so it can be committed and diffed.


def test_a_python_baseline_is_sorted_json_with_the_same_bytes_every_run(py_repo: Path, capsys) -> None:
    found = _check_sorted_and_stable(py_repo, _baseline(capsys), _baseline(capsys))
    assert {item["rule"] for item in found} == RULES
    assert {"rule": "file_without_purpose", "file": "shop/tax.py", "symbol": "", "measure": 0} in found
    assert any(item["symbol"] == "total" and item["rule"] == "function_over_complexity" for item in found)


def test_a_scored_baseline_is_sorted_and_stable_too(py_repo: Path, capsys) -> None:
    (py_repo / "pyproject.toml").write_text(f'[tool.seams]\n{LIMITS}\n[tool.seams.model]\nprovider = "stub"\n'
                                            'model = "stub-1"\n', encoding="utf-8")
    first = _baseline(capsys)
    _check_sorted_and_stable(py_repo, first, _baseline(capsys))
    saved = json.loads(first)
    assert [item["step"] for item in saved["models"]] == ["plan", "guess"] and saved["score"] is not None


def test_a_typescript_baseline_is_sorted_json_with_the_same_bytes_every_run(ts_repo: Path, capsys) -> None:
    found = _check_sorted_and_stable(ts_repo, _baseline(capsys), _baseline(capsys))
    assert any(item["file"].endswith((".ts", ".tsx")) for item in found)


# Criterion 2. An existing baseline is overwritten and the command exits 0.


OLD_BASELINE = json.dumps({"version": 1, "models": [], "score": None,
                           "problems": [{"rule": "gone", "file": "old.py", "symbol": "", "measure": 1}]})


@pytest.mark.parametrize("old", ['{"stale": true}\n', "{not json", OLD_BASELINE])
def test_an_existing_baseline_is_overwritten_and_exits_0(py_repo: Path, capsys, old: str) -> None:
    fresh = _baseline(capsys)
    BASELINE.write_text(old, encoding="utf-8")
    code, out, err = _seams(["baseline"], capsys)
    assert code is ExitCode.CLEAN and err == "" and out.startswith("Wrote .seams/baseline.json with ")
    assert BASELINE.read_bytes() == fresh
    assert sorted(path.name for path in (py_repo / ".seams").iterdir()) == ["baseline.json"]


def test_a_json_run_overwrites_too_and_prints_what_it_wrote(py_repo: Path, capsys) -> None:
    BASELINE.parent.mkdir()
    BASELINE.write_text("{}", encoding="utf-8")
    code, out, _ = _seams(["baseline", "--format", "json"], capsys)
    assert code is ExitCode.CLEAN and json.loads(out) == json.loads(BASELINE.read_text())


# Criterion 3. Right after seams baseline, seams check on unchanged code exits 0.


def test_check_right_after_a_python_baseline_exits_0(py_repo: Path, monkeypatch, capsys) -> None:
    started: list[str] = []
    monkeypatch.setattr(codeseams.js_files.js_helper, "find_node", lambda: started.append("node") or "node")
    _baseline(capsys)
    code, out, err = _seams(["check"], capsys)
    assert code is ExitCode.CLEAN, out + err
    assert "No new problem beyond the baseline in .seams/baseline.json." in out
    assert started == []  # A Python repo never starts Node.


def test_check_right_after_a_scored_baseline_exits_0(py_repo: Path, capsys) -> None:
    _stub(py_repo, extra=f"\n[tool.seams]\n{LIMITS}")
    _baseline(capsys)
    code, out, err = _seams(["check"], capsys)
    assert code is ExitCode.CLEAN, out + err
    assert "No new problem beyond the baseline in .seams/baseline.json." in out


def test_check_right_after_an_overwritten_baseline_exits_0(py_repo: Path, capsys) -> None:
    _baseline(capsys)
    (py_repo / "shop/new.py").write_text("x = 1\n", encoding="utf-8")
    assert _seams(["check"], capsys)[0] is ExitCode.PROBLEMS_FOUND
    _baseline(capsys)
    assert _seams(["check"], capsys)[0] is ExitCode.CLEAN


def test_check_right_after_a_typescript_baseline_exits_0(ts_repo: Path, capsys) -> None:
    _baseline(capsys)
    code, out, err = _seams(["check"], capsys)
    assert code is ExitCode.CLEAN, out + err
    assert "No new problem beyond the baseline in .seams/baseline.json." in out

