"""Test the standalone-install proof step: a new package installs alone outside the tree and its moved tests pass."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from own_source import source_file
from test_package_apply import SHOP, _files, _git, _recording_proxy, _repo, _seams, clean_git  # noqa: F401

import codeseams.proving.standalone_env
from codeseams.exits import ExitCode
from codeseams.proving.proof_standalone import NO_TESTS, OFFLINE, STEP, TIMEOUT, Target, standalone_check

RUNNER = {"shop-textkit", "pytest", "pluggy", "iniconfig", "packaging", "pygments", "exceptiongroup", "tomli",
          "colorama"}


@pytest.fixture
def scratch_temp(tmp_path: Path, monkeypatch) -> Path:
    """Send every temp folder to one place, so a test can see that the step deleted its environment."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def _left_behind(folder: Path) -> list[str]:
    """Return the standalone environments still in the temp folder."""
    return sorted(path.name for path in folder.glob("seams-standalone-*"))


def _alone_test(root: Path) -> str:
    """Return a test file for textkit that checks it runs from a clean install outside the working tree."""
    return "\n".join([
        "import importlib.metadata", "import importlib.util", "import sys", "",
        "from shop.textkit import clean", "", f"ROOT = {str(root.resolve())!r}", "", "",
        "def test_runs_from_the_installed_copy_outside_the_tree():",
        "    assert 'site-packages' in clean.__file__ and not clean.__file__.startswith(ROOT)",
        "    assert not any(str(entry).startswith(ROOT) for entry in sys.path)", "", "",
        "def test_holds_only_the_package_and_the_test_runner():",
        "    names = {dist.metadata['Name'].lower() for dist in importlib.metadata.distributions()}",
        f"    assert 'shop-textkit' in names and names <= {RUNNER!r}, names",
        "    assert importlib.util.find_spec('shop') is None", ""])


def _report(out: list[str]) -> dict:
    """Parse the JSON apply report and return its standalone-install check."""
    report = json.loads("\n".join(out))
    return next(check for check in report["proof"]["checks"] if check["check"] == STEP)


def _saved_step(root: Path) -> dict:
    """Return the standalone-install check from the saved proof."""
    proof = json.loads((root / ".seams" / "proof.json").read_text(encoding="utf-8"))
    return next(check for check in proof["checks"] if check["check"] == STEP)


def _rolled_back(root: Path, before: tuple[str, dict[str, bytes]]) -> None:
    """Assert apply left the checkout as it was and kept the work on one failed branch."""
    assert (_git(root, "rev-parse", "HEAD"), _files(root)) == before
    assert _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    assert len(_git(root, "branch", "--list", "seams/failed-*").splitlines()) == 1


# Criterion 1. A fresh environment with only the package and its declared dependencies, tests against the install.

def test_the_package_installs_alone_and_its_moved_tests_run_against_the_installed_copy(
        tmp_path: Path, monkeypatch, capsys, standalone, scratch_temp) -> None:
    root = tmp_path / "shop"
    root.mkdir()
    root = _repo(root, {"src/shop/textkit/test_alone.py": _alone_test(root)})
    code, out, err = _seams(root, monkeypatch, capsys, "apply", "--json", "--package", "src/shop/textkit")
    assert code is ExitCode.CLEAN, err
    step = _report(out)
    assert step["status"] == "pass", step["evidence"]
    assert (step["tests_run"], step["tests_passed"]) == (3, 3)
    assert step["seconds"] > 0 and step["evidence"].endswith(f"3 tests ran, 3 passed, in {step['seconds']:.1f} s.")
    # Other repository code imports the package through the old path, and that is allowed.
    assert "import shop.textkit as tk" in (root / "src/shop/orders.py").read_text(encoding="utf-8")
    assert step["offending_imports"] == [] and step["failing_tests"] == []
    assert _left_behind(scratch_temp) == []


# Criteria 2 and 3. Importing repository code from inside the package fails the step, and apply rolls back.

def test_a_package_that_imports_other_repository_code_fails_and_apply_rolls_back(
        tmp_path: Path, monkeypatch, capsys, standalone, scratch_temp) -> None:
    leak = SHOP["src/shop/textkit/test_clean.py"] + "\n\ndef test_label():\n    import shop.cart\n    assert shop.cart\n"
    root = _repo(tmp_path / "shop", {"src/shop/textkit/test_clean.py": leak})
    before = (_git(root, "rev-parse", "HEAD"), _files(root))
    code, out, err = _seams(root, monkeypatch, capsys, "apply", "--package", "src/shop/textkit")
    assert code is ExitCode.PROBLEMS_FOUND
    assert "The proof failed at standalone-install." in " ".join(err)
    row = next(line for line in out if STEP in line)
    assert row.split()[:2] == ["fail", STEP]
    assert "Offending import: shop.cart in packages/shop-textkit/src/shop_textkit/test_clean.py line 9." in row
    _rolled_back(root, before)
    assert _saved_step(root)["status"] == "fail"
    assert _left_behind(scratch_temp) == []


def _package_repo(root: Path, init: str, files: dict[str, str] | None = None, dependencies: str = "[]") -> Path:
    """Make a repository holding src/shop and a package shop-money, tracked by git, for calling the step directly."""
    pyproject = ('[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n\n[project]\n'
                 f'name = "shop-money"\nversion = "0.1.0"\ndependencies = {dependencies}\n\n'
                 '[tool.hatch.build.targets.wheel]\npackages = ["src/shop_money"]\n')
    tree = {"src/shop/__init__.py": "", "src/shop/cart.py": "LABEL = 'cart'\n",
            "packages/shop-money/pyproject.toml": pyproject, "packages/shop-money/src/shop_money/__init__.py": init,
            **(files or {})}
    for name, text in tree.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    _git(root, "init", "--quiet")
    _git(root, "add", "--all")
    return root


MONEY = Target("packages/shop-money", "packages/shop-money/src/shop_money", "shop_money")
PASSING = {"packages/shop-money/src/shop_money/test_money.py": "def test_ok():\n    assert True\n"}


def test_an_import_only_found_at_run_time_fails_in_the_fresh_environment(tmp_path: Path, standalone) -> None:
    init = "import importlib\n\nCART = importlib.import_module('shop.cart')\n"
    check = standalone_check(_package_repo(tmp_path, init, PASSING), MONEY, sys.executable)
    assert check.status == "fail"
    assert check.facts["offending_imports"] == ["shop (not importable outside the repository)"]


def test_an_import_inside_a_function_is_found_without_installing(tmp_path: Path, scratch_temp) -> None:
    init = "def label():\n    from shop.cart import LABEL\n    return LABEL\n"
    check = standalone_check(_package_repo(tmp_path, init, PASSING), MONEY, sys.executable)
    assert check.status == "fail"
    assert check.facts["offending_imports"] == [
        "shop.cart in packages/shop-money/src/shop_money/__init__.py line 2",
        "shop.cart.LABEL in packages/shop-money/src/shop_money/__init__.py line 2"]
    assert _left_behind(scratch_temp) == []


# Criterion 4. No moved tests fails unless --no-tests-ok.

def test_no_moved_tests_fails_and_rolls_back_unless_no_tests_ok_is_given(
        tmp_path: Path, monkeypatch, capsys, standalone) -> None:
    root = _repo(tmp_path / "shop")
    before = (_git(root, "rev-parse", "HEAD"), _files(root))
    code, out, err = _seams(root, monkeypatch, capsys, "apply", "--json", "--package", "money")
    assert code is ExitCode.PROBLEMS_FOUND
    step = json.loads("\n".join(out))["proof"]["checks"][-1]
    assert (step["check"], step["status"]) == (STEP, "fail")
    assert step["evidence"].startswith(f"{NO_TESTS}.") and (step["tests_run"], step["tests_passed"]) == (0, 0)
    _rolled_back(root, before)
    code, out, err = _seams(root, monkeypatch, capsys, "apply", "--json", "--package", "money", "--no-tests-ok")
    assert code is ExitCode.CLEAN, err
    step = _report(out)
    assert step["status"] == "pass" and NO_TESTS in step["evidence"]
    assert (step["tests_run"], step["tests_passed"]) == (0, 0)


def test_a_moved_test_file_with_no_tests_in_it_counts_as_no_tests(tmp_path: Path, standalone) -> None:
    empty = {"packages/shop-money/src/shop_money/test_money.py": "def helper():\n    return 1\n"}
    work = _package_repo(tmp_path, "VALUE = 1\n", empty)
    check = standalone_check(work, MONEY, sys.executable)
    assert check.status == "fail" and check.evidence.startswith(f"{NO_TESTS}.")
    assert standalone_check(work, MONEY, sys.executable, no_tests_ok=True).status == "pass"


# Criterion 5. Dependencies come from the local cache. A cache miss is skipped offline, which fails.

def test_a_package_uv_cannot_find_offline_is_skipped_offline_and_fails_the_proof(
        tmp_path: Path, monkeypatch, capsys, standalone) -> None:
    server, seen = _recording_proxy()
    address = f"http://127.0.0.1:{server.getsockname()[1]}"
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(key, address)
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "empty-cache"))
    root = _repo(tmp_path / "shop")
    before = (_git(root, "rev-parse", "HEAD"), _files(root))
    code, out, err = _seams(root, monkeypatch, capsys, "apply", "--package", "src/shop/textkit")
    assert code is ExitCode.PROBLEMS_FOUND
    assert "The proof failed at standalone-install." in " ".join(err)
    row = next(line for line in out if STEP in line)
    assert row.startswith(f"  {OFFLINE} {STEP} uv could not find ")
    assert "in its cache" in row
    assert "Fill the cache once with the network on" in row
    assert _saved_step(root)["status"] == OFFLINE
    _rolled_back(root, before)
    server.close()
    assert seen == []


def test_any_other_install_error_fails_with_the_installers_words_not_offline(tmp_path: Path, standalone) -> None:
    work = _package_repo(tmp_path, "VALUE = 1\n", PASSING, dependencies='["not a valid (( requirement"]')
    check = standalone_check(work, MONEY, sys.executable)
    assert check.status == "fail"
    assert check.evidence.startswith("uv pip install exited ")


def test_without_uv_the_step_fails_and_says_why(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(codeseams.proving.standalone_env.shutil, "which", lambda name: None)
    check = standalone_check(_package_repo(tmp_path, "VALUE = 1\n", PASSING), MONEY, sys.executable)
    assert check.status == "fail" and check.evidence.startswith("uv is not installed")


# Criterion 6. 300 seconds, then a failure. The environment goes either way. Counts, duration and what broke.

def test_the_time_limit_is_300_seconds_and_running_past_it_fails_and_deletes_the_environment(
        tmp_path: Path, standalone, scratch_temp) -> None:
    assert TIMEOUT == 300
    pid_file = tmp_path / "pid"
    slow = {"packages/shop-money/src/shop_money/test_money.py": (
        f"import os, time\n\n\ndef test_slow():\n    open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "    time.sleep(120)\n")}
    started = time.monotonic()
    check = standalone_check(_package_repo(tmp_path / "repo", "VALUE = 1\n", slow), MONEY, sys.executable, timeout=6)
    assert check.status == "fail" and check.evidence.startswith("timed out after 6 s.")
    assert time.monotonic() - started < 30
    assert _left_behind(scratch_temp) == []
    pid = int(pid_file.read_text(encoding="utf-8"))
    for _ in range(50):
        if not _alive(pid):
            break
        time.sleep(0.1)
    assert not _alive(pid)


def _alive(pid: int) -> bool:
    """Say whether a process still runs."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, encoding="utf-8",
                          check=False).stdout.strip()[:1] not in ("Z", "")


def test_a_failing_moved_test_is_named_with_the_counts_and_apply_rolls_back(
        tmp_path: Path, monkeypatch, capsys, standalone, scratch_temp) -> None:
    failing = SHOP["src/shop/textkit/test_clean.py"] + "\n\ndef test_bad():\n    assert slugify('A') == 'b'\n"
    root = _repo(tmp_path / "shop", {"src/shop/textkit/test_clean.py": failing})
    before = (_git(root, "rev-parse", "HEAD"), _files(root))
    code, out, _ = _seams(root, monkeypatch, capsys, "apply", "--json", "--package", "src/shop/textkit")
    assert code is ExitCode.PROBLEMS_FOUND
    step = json.loads("\n".join(out))["proof"]["checks"][-1]
    assert (step["check"], step["status"]) == (STEP, "fail")
    assert (step["tests_run"], step["tests_passed"]) == (2, 1)
    assert step["failing_tests"] == ["shop_textkit.test_clean::test_bad"]
    assert "Failing test: shop_textkit.test_clean::test_bad." in step["evidence"]
    assert f"2 tests ran, 1 passed, in {step['seconds']:.1f} s." in step["evidence"]
    _rolled_back(root, before)
    assert _left_behind(scratch_temp) == []


def test_the_step_modules_have_docstrings_and_short_functions() -> None:
    for name in ("proof_standalone", "standalone_env"):
        tree = ast.parse(source_file(name).read_text(encoding="utf-8"))
        assert ast.get_docstring(tree), name
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert node.end_lineno - node.lineno + 1 <= 40, f"{name}.{node.name}"
