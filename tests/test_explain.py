"""seams explain reads what a codebase is made of with no model, and lets a model only put it into words."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from codeseams.cli import run as main

FILES = {
    "README.md": "# Shop\n\n![logo](x.png)\n\nShop sells things from a [small](http://x) counter in a town.\n",
    "pyproject.toml": '[project]\nname = "shop"\nversion = "1"\ndescription = "Sell things."\n[project.scripts]\nshop = "shop.cli:main"\n',
    "src/shop/__init__.py": "",
    "src/shop/cli.py": '"""Run the shop."""\nfrom shop.money.add import add\n\n\ndef main():\n    return add(1, 2)\n',
    "src/shop/money/__init__.py": '"""Everything about money."""\n',
    "src/shop/money/add.py": '"""Add amounts."""\n\n\ndef add(a, b):\n    return a + b\n',
    "tests/test_shop.py": "from shop.cli import main\n",
}


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name, text in FILES.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_without_a_model_it_says_what_the_code_and_the_readme_say(shop: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["explain", "--facts"]) == 0
    said = capsys.readouterr().out
    assert said.startswith("shop. Sell things.") and "Everything about money." in said
    assert "src/shop/cli.py, the command shop. It goes through shop, money." in said
    assert "Start with src/shop/money/add.py, because 1 file in other parts uses it." in said
    assert main(["explain", "money", "--facts"]) == 0 and "Add amounts." in capsys.readouterr().out
    assert main(["explain", "nothing", "--facts"]) == 1 and "The parts are" in capsys.readouterr().err


def test_save_keeps_all_of_it_and_says_nothing_came_from_a_model(shop: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["explain", "--facts", "--save"]) == 0 and "Saved in explain.json." in capsys.readouterr().out
    found = json.loads((shop / "explain.json").read_text())
    assert found["purpose"]["readme"] == "Shop sells things from a small counter in a town." and found["size"]["files"] == 4
    assert "model_written" not in json.dumps({key: value for key, value in found.items() if key != "about"})
    (shop / "docs").mkdir()
    assert main(["explain", "--facts", "--save"]) == 0 and (shop / "docs/explain.json").is_file()


def test_a_models_words_are_kept_apart_and_a_missing_part_is_asked_again(shop: Path, capsys: pytest.CaptureFixture[str]) -> None:
    answer = {"one_line": "It sells.", "who": "Shopkeepers.", "parts": {"shop": {"does": "Runs it.", "how": "Simply."}}}
    model = shop / "model.py"
    model.write_text("import json, pathlib\nseen = pathlib.Path('seen')\n"
                     f"answer = {answer!r}\nif seen.exists():\n    answer = {{'parts': {{'money': {{'does': 'Adds money.', 'how': 'By adding.'}}}}}}\n"
                     "seen.write_text('1')\nprint(json.dumps(answer))\n")
    (shop / "seams.toml").write_text(f"[model]\nprovider = 'command'\nargv = [{sys.executable!r}, 'model.py']\n[limits]\n")
    assert main(["explain", "--estimate"]) == 0 and "Estimate. 1 call" in capsys.readouterr().out and not (shop / "seen").exists()
    model_file = model.read_text()
    model.unlink()
    (shop / "tests/model.py").write_text(model_file)
    (shop / "seams.toml").write_text(f"[model]\nprovider = 'command'\nargv = [{sys.executable!r}, 'tests/model.py']\n")
    assert main(["explain", "--json"]) == 0
    found = json.loads(capsys.readouterr().out)
    money = next(item for item in found["parts"] if item["name"] == "money")
    assert money["model_written"]["does"] == "Adds money." and money["says"] == "Everything about money."
    assert found["purpose"]["model_written"]["one_line"] == "It sells." and all("model_written" in item for item in found["parts"])


def test_a_folder_with_no_code_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["explain"]) == 2 and "no Python" in capsys.readouterr().err


def test_a_part_the_model_never_describes_does_not_lose_the_rest(shop: Path, capsys: pytest.CaptureFixture[str]) -> None:
    answer = {"one_line": "It sells.", "who": "Shopkeepers.", "parts": {"shop": {"does": "Runs it.", "how": "Simply."}, "money": {"does": "Adds.", "how": ""}}}
    (shop / "tests/model.py").write_text(f"import json\nprint(json.dumps({answer!r}))\n")
    (shop / "seams.toml").write_text(f"[model]\nprovider = 'command'\nargv = [{sys.executable!r}, 'tests/model.py']\n")
    assert main(["explain", "--json"]) == 0
    parts = {item["name"]: item for item in json.loads(capsys.readouterr().out)["parts"]}
    assert parts["shop"]["model_written"]["does"] == "Runs it." and "model_written" not in parts["money"]


def test_a_package_inside_the_project_is_a_part_and_the_rest_is_still_told_apart(shop: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from codeseams.explain import _main_folder

    small = shop / "packages/shop-text"
    (small / "src/shop/text").mkdir(parents=True)
    (small / "src/shop/text/__init__.py").write_text('"""Write text."""\n' + "".join(f"X{n} = {n}\n" for n in range(40)))
    (small / "pyproject.toml").write_text('[project]\nname = "shop-text"\n')
    (shop / "pyproject.toml").write_text(FILES["pyproject.toml"] + '[tool.hatch.build.targets.wheel]\npackages = ["src/shop", "packages/shop-text/src/shop"]\n')
    assert main(["explain", "--facts", "--json"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert {item["name"] for item in found["parts"]} == {"shop-text", "money", "shop"} and found["size"]["main_folder"] == "src/shop"
    assert _main_folder({}) == ""
