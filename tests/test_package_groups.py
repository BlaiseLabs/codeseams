"""Packages hidden in a crowded folder are found with no model, in Python and in JavaScript, and can be moved together."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from codeseams.cli import run as main
from codeseams.js_files.js_helper import HelperError, find_node
from codeseams.packaging.package_groups import Code, find_groups
from codeseams.proving.proof import import_roots


def _code(*uses: str, **lines: int) -> Code:
    files = {f"src/app/{name}.py": count for name, count in lines.items()}
    links: dict[str, set[str]] = {}
    for item in uses:
        one, _, others = item.partition(">")
        links[f"src/app/{one}.py"] = {f"src/app/{other}.py" for other in others.split(",")}
    return Code(files, links, "python")


PAD = {f"{word}{number}": 100 for number, word in enumerate(["ant", "bee", "cat", "dog", "elk", "fox", "gnu", "hen", "ibis", "jay"])}


def test_a_family_leaves_with_what_it_borrows_and_leaves_behind_what_needs_the_rest() -> None:
    code = _code("money_add>rates", "money_cli>" + ",".join(PAD), "ant0>money_add,money_tax", money_add=200, money_tax=200, money_cli=90, rates=40, **PAD)
    (group,) = find_groups(code)
    assert group.folder == "src/app/money" and group.used_by == 1 and not group.needs
    assert group.files == ["src/app/money_add.py", "src/app/money_tax.py", "src/app/rates.py"]


def test_a_file_two_groups_need_becomes_its_own_group_when_it_is_big_enough() -> None:
    names = {"money_add": 200, "money_tax": 200, "text_wrap": 200, "text_join": 200, "rates": 120, **PAD}
    found = {group.name: group for group in find_groups(_code("money_add>rates", "text_wrap>rates", "ant0>money_add,money_tax,text_wrap,text_join", **names))}
    assert set(found) == {"money", "text", "rate"} and found["money"].needs == ["rate"] and found["text"].needs == ["rate"]
    names["rates"] = 20
    small = {group.name: group for group in find_groups(_code("money_add>rates", "text_wrap>rates", "ant0>money_add,money_tax,text_wrap,text_join", **names))}
    assert set(small) == {"money", "text"} and sorted(map(len, (item.files for item in small.values()))) == [2, 3]


def test_groups_that_need_each_other_are_one() -> None:
    names = {"money_add": 200, "money_tax": 200, "text_wrap": 200, "text_join": 200, **PAD}
    found = find_groups(_code("money_add>text_wrap", "text_join>money_tax", "ant0>money_add,text_join", **names))
    assert len(found) == 1 and len(found[0].files) == 4


def _project(root: Path, monkeypatch: pytest.MonkeyPatch, script: bool) -> None:
    end = "ts" if script else "py"
    line = (lambda name, count: "".join(f"export const {name}{n} = {n};\n" for n in range(count))) if script else (
        lambda name, count: "".join(f"{name}{n} = {n}\n" for n in range(count)))
    use = (lambda name, other: f'import {{ {name}1 }} from "./{other}";\n') if script else (lambda name, other: f"from .{other} import {name}1\n")
    keep = (lambda name: f"export const kept_{name} = {name}1;\n") if script else (lambda name: f"KEPT_{name} = {name}1\n")
    files = {f"src/{word}.{end}": line("x", 60) for word in PAD}
    files[f"src/moneyAdd.{end}" if script else "src/money_add.py"] = line("a", 200)
    files[f"src/moneyTax.{end}" if script else "src/money_tax.py"] = use("a", "moneyAdd" if script else "money_add") + line("t", 200) + keep("a")
    files[f"src/ant0.{end}"] = use("a", "moneyAdd" if script else "money_add") + use("t", "moneyTax" if script else "money_tax") + keep("a") + keep("t")
    if not script:
        files["src/__init__.py"] = ""
    for name, text in files.items():
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text(text)
    for command in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
        subprocess.run(["git", *command], cwd=root, check=True)
    monkeypatch.chdir(root)


@pytest.mark.parametrize("script", [False, True], ids=["python", "typescript"])
def test_a_hidden_package_is_found_moved_and_then_seen_as_ready(script: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    if script:
        try:
            find_node()
        except HelperError:
            pytest.skip("Node is not installed here.")
    _project(tmp_path, monkeypatch, script)
    assert main(["packages"]) == 0
    assert "src/money (" in (said := capsys.readouterr().out) and "To move first: 2 files" in said
    assert main(["folders", "--packages", "--move", "--tests", f"{sys.executable} -c 1"]) == 0, capsys.readouterr()
    assert (tmp_path / ("src/money/index.ts" if script else "src/money/__init__.py")).is_file()
    capsys.readouterr()
    assert main(["packages", "--format", "json"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert "src/money" in [item["name"] for item in found["candidates"]] and not found["groups"]


def test_folders_can_be_edited_and_given_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _project(tmp_path, monkeypatch, False)
    assert main(["folders", "--packages", "--json"]) == 0
    found = json.loads(capsys.readouterr().out)
    found["folders"][0]["groups"][0].update(folder="src/cash", purpose="Count cash.")
    (tmp_path / ".seams").mkdir()
    (tmp_path / ".seams/mine.json").write_text(json.dumps(found))
    assert main(["folders", "--use", ".seams/mine.json", "--move", "--tests", f"{sys.executable} -c 1"]) == 0, capsys.readouterr()
    assert (tmp_path / "src/cash/__init__.py").read_text() == '"""Count cash."""\n'
    capsys.readouterr()
    assert main(["folders", "--use", ".seams/mine.json"]) == 2 and "is not there" in capsys.readouterr().err


def test_a_sample_project_in_the_tests_is_never_on_the_import_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _project(tmp_path, monkeypatch, False)
    for name in ("packages/shop-tax/src/shop/tax/__init__.py", "packages/shop-tax/pyproject.toml", "tests/fixtures/one/src/shop/__init__.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    roots = import_roots(tmp_path)
    assert "packages/shop-tax/src" in roots and not any("fixtures" in root for root in roots)


def test_the_same_code_always_gets_the_same_groups(tmp_path: Path) -> None:
    script = ("from test_package_groups import _code, PAD\nfrom codeseams.packaging.package_groups import find_groups\n"
              "names = {f'{w}_{n}': 100 for w in ('money', 'text', 'tax', 'rate') for n in 'abc'} | {'zed': 20} | PAD\n"
              "links = ['money_a>zed', 'text_a>zed', 'ant0>money_a,text_a,tax_a,rate_a']\n"
              "print([(g.name, g.files, g.needs) for g in find_groups(_code(*links, **names))])")
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(item for item in [str(Path(__file__).parent), *sys.path] if item)}
    said = {subprocess.run([sys.executable, "-c", script], env={**environment, "PYTHONHASHSEED": str(seed)}, capture_output=True,
                           text=True, check=True).stdout for seed in range(6)}
    assert len(said) == 1
