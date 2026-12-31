"""A folder becomes a package of its own that the main package still carries, in Python and in npm."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from codeseams.cli import run as main
from codeseams.packaging.package_apply import _bundled_spec  # noqa: F401 - the JS route starts here
from codeseams.packaging.package_bundle import _url

FILES = {
    "src/shop/__init__.py": '"""A shop."""\n\n__version__ = "1"\n',
    "src/shop/sell.py": '"""Sell."""\nfrom shop.money.add import add\nfrom shop.text import title\nfrom shop.tax.rate import RATE\n\n\ndef sell():\n    return title(add(1, RATE))\n',
    "src/shop/money/__init__.py": '"""Everything about money."""\n',
    "src/shop/money/add.py": '"""Add."""\nfrom shop.tax.rate import RATE\n\n\ndef add(a, b):\n    return a + b * RATE\n',
    "src/shop/tax/__init__.py": '"""Know the tax."""\n',
    "src/shop/tax/rate.py": '"""Rates."""\nRATE = 1\n',
    "src/shop/text/__init__.py": '"""Write text."""\nfrom shop.sell import sell as _sell  # a loop on purpose\n\n\ndef title(x):\n    return str(x)\n',
    "tests/test_money.py": "from shop.money.add import add\nfrom shop.tax.rate import RATE\n\n\ndef test_add():\n    assert add(1, RATE) == 2\n",
    "tests/test_tax.py": "from shop.tax.rate import RATE\n\n\ndef test_rate():\n    assert RATE == 1\n",
    "pyproject.toml": '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n\n[project]\nname = "shop"\nversion = "1"\nrequires-python = ">=3.10"\n'
                      '[project.urls]\nRepository = "https://github.com/someone/shop"\n[project.entry-points."shop.rates"]\nplain = "shop.tax.rate:RATE"\n\n'
                      '[tool.hatch.build.targets.wheel]\npackages = ["src/shop"]  # keep me\n\n[tool.pytest.ini_options]\npythonpath = ["src"]\n\n'
                      f"[tool.seams.proof]\ntest_command = [{sys.executable!r}, '-m', 'pytest', '-q', '-p', 'no:cacheprovider']\n",
}


def _git(root: Path, *arguments: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *arguments], cwd=root, check=True, capture_output=True)


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    if shutil.which("uv") is None:
        pytest.skip("uv is not installed here.")
    for name, text in FILES.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "x")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_no_import_changes_and_the_main_package_still_has_everything(shop: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["apply", "--package", "tax", "--bundled"]) == 0, capsys.readouterr()
    said = capsys.readouterr().out
    assert "pass     installs alone" in said and "pass     one install has it all" in said
    assert 'pip install "shop-tax @ git+https://github.com/someone/shop#subdirectory=packages/shop-tax"' in said
    assert (shop / "packages/shop-tax/src/shop/tax/rate.py").read_text() == FILES["src/shop/tax/rate.py"]
    assert (shop / "src/shop/sell.py").read_text() == FILES["src/shop/sell.py"] and not (shop / "src/shop/tax").exists()
    settings = (shop / "pyproject.toml").read_text()
    assert 'packages = ["packages/shop-tax/src/shop", "src/shop"]  # keep me' in settings and "dependencies" not in settings
    assert 'plain = "shop.tax.rate:RATE"' in (shop / "packages/shop-tax/pyproject.toml").read_text()
    changed = subprocess.run(["git", "diff", "--name-only", "HEAD~1", "--", "tests"], cwd=shop, capture_output=True, text=True, check=True)
    assert changed.stdout == ""


def test_a_package_can_need_another_one_in_the_same_repository(shop: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["apply", "--package", "money", "--bundled"]) == 1
    assert "still uses src/shop/tax/rate.py. Make that a package first" in capsys.readouterr().err
    assert main(["apply", "--package", "tax", "--bundled"]) == 0
    assert main(["apply", "--package", "money", "--bundled"]) == 0, capsys.readouterr()
    text = (shop / "packages/shop-money/pyproject.toml").read_text()
    assert '"shop-tax @ git+https://github.com/someone/shop#subdirectory=packages/shop-tax"' in text and "allow-direct-references = true" in text
    assert main(["packages", "--write-map"]) == 0 and "## shop-money" in (shop / "PACKAGES.md").read_text()


def test_two_folders_can_share_one_package(shop: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["apply", "--package", "money", "--bundled", "--with", "tax", "--json"]) == 0
    made = json.loads(capsys.readouterr().out)["package"]
    assert made["name"] == "shop-money" and made["tests_that_need_only_it"] == ["tests/test_money.py", "tests/test_tax.py"]
    assert main(["undo"]) == 0 and (shop / "src/shop/tax/rate.py").is_file()


def test_what_cannot_be_carried_is_refused_and_nothing_changes(shop: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["apply", "--package", "text", "--bundled"]) == 1
    assert "still uses src/shop/sell.py" in capsys.readouterr().err
    (shop / "pyproject.toml").write_text(FILES["pyproject.toml"].replace("hatchling.build", "flit_core.buildapi").replace('["hatchling"]', '["flit_core"]'))
    _git(shop, "commit", "-qam", "y")
    assert main(["apply", "--package", "tax", "--bundled"]) == 2 and "built with hatchling" in capsys.readouterr().err
    assert main(["apply", "--bundled"]) == 2


def test_a_login_in_the_git_address_is_never_written(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "remote", "add", "origin", "https://me:secret@github.com/a/b.git")
    assert _url(tmp_path, {}) == "https://github.com/a/b"
    _git(tmp_path, "remote", "set-url", "origin", "git@github.com:a/b.git")
    assert _url(tmp_path, {}) == "https://github.com/a/b"
