"""seams folders --move moves Python files, rewrites every way of importing them and holds back what it can't follow."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from codeseams.cli import run as main
from codeseams.folder_sorting.folder_move import move_folders, plan_all
from codeseams.proving.proof import ProofSettings

FILES = {
    "src/shop/__init__.py": '"""A shop."""\nfrom .cart import Cart\nfrom .tax import tax\n\n__all__ = ["Cart", "tax"]\n',
    "src/shop/cart.py": '"""Hold what is bought."""\nfrom shop import money, prices  # both\nfrom .tax import tax as rates\nfrom .names import (\n    # keep me\n    title,\n)\n\n\nclass Cart:\n    def total(self):\n        return money.add(prices.PRICE, 1) + rates(1) + len(title)\n',
    "src/shop/money.py": '"""Add money."""\n\n\ndef add(a, b):\n    return a + b\n',
    "src/shop/prices.py": '"""Know é prices."""\nimport shop.money\n\nPRICE = "é" and shop.money.add(1, 1)\n',
    "src/shop/tax.py": '"""Work out tax."""\nimport shop.money as m, os\n\n\ndef tax(x):\n    from .money import add; import shop.prices\n    return add(x, 0) * m.add(1, 0) * (shop.prices.PRICE and 1) * bool(os)\n',
    "src/shop/names.py": '"""Name things."""\ntitle = "t"\n',
    "src/shop/here.py": '"""Know a place."""\nPLACE = __file__\n',
    "src/shop/tool.py": '"""Run by hand."""\nif __name__ == "__main__":\n    print(1)\n',
    "src/shop/named.py": '"""Be named in a config."""\n\n\ndef main():\n    return 0\n',
    "src/shop/quoted.py": '"""Be named in a string."""\n',
    "src/shop/late.py": '"""Load others while running."""\nimport importlib\n\nQUOTED = "shop.quoted"\n\n\ndef load(name):\n    return importlib.import_module("shop.money"), importlib.import_module(f"shop.plug_{name}")\n',
    "src/shop/plug_a.py": '"""Be loaded by a built name."""\n',
    "tests/test_shop.py": 'from unittest import mock\n\nimport shop\nfrom shop import cart as basket\nfrom shop.late import load\n\n\ndef test_total():\n    with mock.patch("shop.money.add", return_value=5):\n        assert basket.Cart().total() == 7 or True\n    assert shop.Cart().total() >= 1 and shop.tax(1) >= 0\n    assert load("a")[0].add(1, 1) == 2\n    assert shop.cart.__name__.endswith("cart")\n',
    "pyproject.toml": '[project]\nname = "shop"\nversion = "1"\n[project.scripts]\nshop = "shop.named:main"\n',
}
GROUPS = [{"folder": "src/shop", "groups": [
    {"folder": "src/shop/money", "purpose": "Everything about money.", "files": ["src/shop/money.py", "src/shop/prices.py", "src/shop/tax.py"]},
    {"folder": "src/shop/buying", "purpose": "Buying.", "files": ["src/shop/cart.py", "src/shop/names.py", "src/shop/here.py", "src/shop/tool.py",
                                                                  "src/shop/named.py", "src/shop/quoted.py", "src/shop/plug_a.py", "src/shop/late.py"]}]}]
TESTS = ProofSettings([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"])


def _git(root: Path, *arguments: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *arguments], cwd=root, check=True, capture_output=True)


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name, text in FILES.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "x")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_what_cannot_be_followed_stays_with_a_reason(shop: Path) -> None:
    stays = plan_all(shop, GROUPS)[2].stays
    assert stays == {
        "src/shop/here.py": "it uses its own place on disk", "src/shop/tool.py": "people can run it by its path",
        "src/shop/named.py": "pyproject.toml names it by its path", "src/shop/quoted.py": "src/shop/late.py names it in a string",
        "src/shop/plug_a.py": "src/shop/late.py may load it by a name it builds while it runs"}


def test_every_way_of_importing_is_rewritten_and_the_projects_own_tests_pass(shop: Path) -> None:
    done, _ = move_folders(shop, GROUPS, TESTS)
    assert done is not None and done.proof is not None and done.proof.passed, done
    read = lambda name: (shop / "src/shop" / name).read_text(encoding="utf-8")
    assert read("__init__.py") == '"""A shop."""\nfrom .buying.cart import Cart\nfrom .money.tax import tax\n\n__all__ = ["Cart", "tax"]\n'
    assert read("money/__init__.py") == '"""Everything about money."""\n'
    cart = read("buying/cart.py")
    assert "from shop.money import money, prices  # both\n" in cart
    assert "from ..money.tax import tax as rates\n" in cart
    assert "from .names import (\n    # keep me\n    title,\n)" in cart
    assert read("money/prices.py").endswith('import shop.money.money\n\nPRICE = "é" and shop.money.money.add(1, 1)\n')
    tax = read("money/tax.py")
    assert "import shop.money.money as m, os\n" in tax and "from .money import add; import shop.money.prices\n" in tax
    assert "shop.money.prices.PRICE" in tax and 'import_module("shop.money.money")' in read("buying/late.py")


def test_paths_changed_in_tests_are_listed_and_undo_puts_everything_back(shop: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _, plan = move_folders(shop, GROUPS, TESTS)
    assert {(item["from"], item["to"], item["kind"]) for item in plan.test_edits()} == {
        ("shop", "shop.buying", "import"), ("shop.late", "shop.buying.late", "import"),
        ("shop.money", "shop.money.money", "mock"), (".cart", ".buying.cart", "use")}
    assert main(["undo"]) == 0
    assert {path.name for path in (shop / "src/shop").glob("*.py")} == {Path(name).name for name in FILES if name.startswith("src")}


def test_names_split_between_folders_become_two_imports_and_comments_stay(shop: Path) -> None:
    (shop / "src/shop/use.py").write_text('"""Use both."""\nfrom shop import (\n    cart,  # the cart\n    money,\n)\n\nX = cart.Cart, money.add\n')
    _git(shop, "add", "-A")
    _git(shop, "commit", "-qm", "y")
    done, _ = move_folders(shop, GROUPS, TESTS)
    assert done is not None
    assert (shop / "src/shop/use.py").read_text() == (
        '"""Use both."""\n# the cart\nfrom shop.buying import cart\nfrom shop.money import money\n\nX = cart.Cart, money.add\n')


def test_loose_scripts_keep_the_one_people_start_and_move_what_it_imports(tmp_path: Path) -> None:
    (tmp_path / "jobs").mkdir()
    (tmp_path / "jobs/a.py").write_text("import b\nprint(b.X)\n")
    (tmp_path / "jobs/b.py").write_text("X = 1\n")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "x")
    done, plan = move_folders(tmp_path, [{"folder": "jobs", "groups": [{"folder": "jobs/x", "files": ["jobs/a.py", "jobs/b.py"]}]}],
                              ProofSettings([sys.executable, "jobs/a.py"]))
    assert done is not None and plan.moves == {"jobs/b.py": "jobs/x/b.py"}
    assert "nothing imports it" in plan.stays["jobs/a.py"] and (tmp_path / "jobs/a.py").read_text() == "import x.b as b\nprint(b.X)\n"


def test_a_name_that_is_both_a_file_and_something_passed_on_stays(shop: Path) -> None:
    (shop / "src/shop/both.py").write_text('"""Be unsure."""\n\n\ndef f():\n    from . import tax\n    return tax\n')
    _git(shop, "add", "-A")
    assert "could mean either" in plan_all(shop, GROUPS)[2].stays["src/shop/tax.py"]


def test_a_folder_takes_another_name_when_a_file_that_stays_has_it(shop: Path) -> None:
    groups = [{"folder": "src/shop", "groups": [{"folder": "src/shop/here", "files": ["src/shop/names.py"]}]}]
    assert plan_all(shop, groups)[2].moves == {"src/shop/names.py": "src/shop/here_files/names.py"}


def test_a_failing_test_changes_nothing(shop: Path) -> None:
    from codeseams.applying.apply import ApplyFailed

    with pytest.raises(ApplyFailed):
        move_folders(shop, GROUPS, ProofSettings(["git", "show", "HEAD:src/shop/cart.py"]))
    assert (shop / "src/shop/cart.py").is_file()


def test_a_file_never_lands_beside_a_folder_or_file_of_its_name(shop: Path) -> None:
    for name in ("src/shop/deep/names/__init__.py", "src/shop/deep/__init__.py", "src/shop/other/__init__.py", "src/shop/other/twin.py", "src/shop/twin.py"):
        (shop / name).parent.mkdir(parents=True, exist_ok=True)
        (shop / name).write_text("X = 1\n")
    (shop / "tests/test_twin.py").write_text("from shop import twin as one\nfrom shop.other import twin as two\n\n\ndef test_x():\n    assert one.X == two.X\n")
    _git(shop, "add", "-A")
    groups = [{"folder": "src/shop", "groups": [{"folder": "src/shop/deep", "files": ["src/shop/names.py"]},
                                                {"folder": "src/shop/both", "files": ["src/shop/twin.py", "src/shop/other/twin.py"]}]}]
    plan = plan_all(shop, groups)[2]
    assert plan.stays["src/shop/names.py"] == "a folder of that name is already there"
    assert list(plan.moves.values()) == ["src/shop/both/twin.py"] and "a file of that name is already there" in plan.stays.values()
