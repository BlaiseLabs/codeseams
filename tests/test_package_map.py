"""Test the package map: one PACKAGES.md entry per workspace package, hand edits kept, and the same entries as data."""

from __future__ import annotations

import ast
import json
import socket
from pathlib import Path

import pytest
from own_source import source_file
from test_package_apply import _files, _git, _repo, _seams, clean_git  # noqa: F401  (clean_git is an autouse fixture)

import codeseams.cli
import codeseams.packaging.package_apply
import codeseams.packaging.package_cli
from codeseams.exits import ExitCode
from codeseams.package_map.package_map_file import MAP_FILE, map_entries, read_map, render_map, write_map
from codeseams.proving.proof import Check
from codeseams.proving.proof_standalone import STEP

WORKSPACE = {
    "pyproject.toml": ('[project]\nname = "shop"\nversion = "0.1.0"\n\n[tool.uv.workspace]\n'
                       'members = ["packages/*"]\nexclude = ["packages/old"]\n'),
    "packages/alpha/pyproject.toml": ('[project]\nname = "Shop_Alpha"\nversion = "0.1.0"\n'
                                      'description = "Format and parse money amounts for display."\n'
                                      'dependencies = ["requests>=2,<3", "attrs"]\n'),
    "packages/alpha/src/shop_alpha/__init__.py": ('"""Money."""\n\nfrom .parts import parse\n\n__all__ = ["fmt", "parse"]\n\n\n'
                                                  "def fmt(x):\n    return x\n\n\ndef helper():\n    return 1\n"),
    "packages/alpha/src/shop_alpha/parts.py": "def parse(x):\n    return x\n",
    "packages/beta/pyproject.toml": '[project]\nname = "beta"\nversion = "0.1.0"\n',
    "packages/beta/README.md": "# beta\n\n## Purpose\n\nTurn titles into slugs.\n",
    "packages/beta/beta/__init__.py": ("from .inner import Slug\n\nLIMIT = 3\n\n\nclass Shout:\n    pass\n\n\n"
                                       "def _private():\n    pass\n\n\ndef slug(x):\n    return x\n"),
    "packages/beta/beta/inner.py": "class Slug:\n    pass\n",
    "packages/old/pyproject.toml": '[project]\nname = "old"\nversion = "0.1.0"\n',
    "packages/notes/README.md": "Not a package, it has no pyproject.toml.\n",
    "package.json": json.dumps({"name": "shop-web", "private": True, "workspaces": ["web/*"]}),
    "web/gamma/package.json": json.dumps({"name": "@shop/gamma", "private": True, "exports": {".": "./dist/index.js"},
                                          "dependencies": {"zod": "^3.0.0", "date-fns": "^2.0.0"}}),
    "web/gamma/src/index.ts": ("// export function commented(): void {}\nexport function total(a: number): number "
                               "{ return a }\nexport const RATE = 2\nexport type Money = number\n"
                               "export { inner as renamed } from './inner'\nexport * from './util'\n"
                               "export default class Cart {}\n"),
    "web/gamma/src/inner.ts": "export function inner() {}\n",
    "web/gamma/src/util.ts": "export async function fetchRate() {}\nexport default 1\n",
}


def _tree(root: Path, files: dict[str, str]) -> Path:
    """Write the files under *root*."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


@pytest.fixture
def no_model_or_network(monkeypatch):
    """Fail the test if the map loads a model or opens a socket."""
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("the package map must not call a model or the network")

    monkeypatch.setattr(codeseams.cli, "load_model", refuse)
    monkeypatch.setattr(codeseams.packaging.package_cli, "load_model", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.fixture
def alone_passes(monkeypatch):
    """Stand in for the standalone-install step, which needs uv. Its own tests live in test_standalone.py."""
    monkeypatch.setattr(codeseams.packaging.package_apply, "standalone_check",
                        lambda *_, **__: Check(STEP, "pass", "Stood in for the install in this test."))


def test_every_uv_and_npm_workspace_member_gets_one_entry_from_its_code(tmp_path: Path) -> None:
    entries = map_entries(_tree(tmp_path, WORKSPACE))
    assert [entry["name"] for entry in entries] == ["@shop/gamma", "beta", "shop-alpha"]
    gamma, beta, alpha = entries
    assert alpha == {"name": "shop-alpha", "use": "Format and parse money amounts for display.",
                     "when": "Reach for it when your code needs `fmt` and `parse`.", "workspace": "uv",
                     "folder": "packages/alpha", "entry": "packages/alpha/src/shop_alpha/__init__.py",
                     "public_names": ["fmt", "parse"], "dependencies": ["attrs", "requests>=2,<3"]}
    assert beta["use"] == "Turn titles into slugs."
    assert beta["public_names"] == ["LIMIT", "Shout", "Slug", "slug"]
    assert beta["when"] == "Reach for it when your code needs `LIMIT`, `Shout`, `Slug` and 1 more name."
    assert gamma["workspace"] == "npm" and gamma["entry"] == "web/gamma/src/index.ts"
    assert gamma["public_names"] == ["Money", "RATE", "default", "fetchRate", "renamed", "total"]
    assert gamma["dependencies"] == ["date-fns@^2.0.0", "zod@^3.0.0"]
    assert gamma["use"] == "no description"


def test_the_report_data_holds_the_same_entries_as_packages_md(tmp_path: Path, monkeypatch, capsys,
                                                                no_model_or_network) -> None:
    root = _tree(tmp_path, WORKSPACE)
    code, out, _err = _seams(root, monkeypatch, capsys, "packages", "--write-map")
    assert code is ExitCode.CLEAN
    assert out == ["Wrote PACKAGES.md with 3 packages."]
    on_disk = read_map((root / MAP_FILE).read_text(encoding="utf-8"))
    code, out, _err = _seams(root, monkeypatch, capsys, "packages", "--map", "--format", "json")
    report = json.loads("\n".join(out))
    assert code is ExitCode.CLEAN
    assert report["packages"] == on_disk == map_entries(root)
    assert [entry["name"] for entry in on_disk] == ["@shop/gamma", "beta", "shop-alpha"]
    assert _seams(root, monkeypatch, capsys, "packages", "--write-map")[1] == ["PACKAGES.md is up to date with 3 packages."]
    assert _seams(root, monkeypatch, capsys, "packages", "--map")[1] == render_map(on_disk).splitlines()


def test_hand_edits_to_use_and_when_lines_survive_and_the_rest_follows_the_code(tmp_path: Path) -> None:
    root = _tree(tmp_path, WORKSPACE)
    write_map(root)
    path = root / MAP_FILE
    text = path.read_text(encoding="utf-8")
    text = text.replace("Use: Format and parse money amounts for display.", "Use: Money, written by hand.")
    text = text.replace("When to use: Reach for it when your code needs `fmt` and `parse`.",
                        "When to use: Open it before you touch a price.")
    text = text.replace("Public names: `fmt`, `parse`", "Public names: `typo`")
    path.write_text(text + "\nSome note at the end.\n", encoding="utf-8")
    init = root / "packages/alpha/src/shop_alpha/__init__.py"
    init.write_text(init.read_text(encoding="utf-8").replace('["fmt", "parse"]', '["fmt", "helper", "parse"]'),
                    encoding="utf-8")
    assert write_map(root).changed
    alpha = {entry["name"]: entry for entry in read_map(path.read_text(encoding="utf-8"))}["shop-alpha"]
    assert alpha["use"] == "Money, written by hand."
    assert alpha["when"] == "Open it before you touch a price."
    assert alpha["public_names"] == ["fmt", "helper", "parse"]


def test_an_emptied_use_line_is_seeded_again_and_a_removed_package_leaves_the_map(tmp_path: Path) -> None:
    root = _tree(tmp_path, WORKSPACE)
    write_map(root)
    path = root / MAP_FILE
    path.write_text(path.read_text(encoding="utf-8").replace("Use: Turn titles into slugs.", "Use:"), encoding="utf-8")
    (root / "packages/beta/pyproject.toml").unlink()
    write_map(root)
    entries = {entry["name"]: entry for entry in read_map(path.read_text(encoding="utf-8"))}
    assert sorted(entries) == ["@shop/gamma", "shop-alpha"]
    (root / "packages/beta/pyproject.toml").write_text('[project]\nname = "beta"\n', encoding="utf-8")
    write_map(root)
    assert {entry["name"]: entry for entry in read_map(path.read_text(encoding="utf-8"))}["beta"]["use"] == \
        "Turn titles into slugs."


def test_with_no_packages_no_map_is_written(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _tree(tmp_path, {"pyproject.toml": '[project]\nname = "solo"\n', "src/solo.py": "X = 1\n"})
    code, out, _err = _seams(root, monkeypatch, capsys, "packages", "--write-map")
    assert code is ExitCode.CLEAN
    assert out == ["No workspace packages, so there is no package map to write."]
    assert not (root / MAP_FILE).exists()
    code, out, _err = _seams(root, monkeypatch, capsys, "packages", "--map", "--format", "json")
    assert json.loads("\n".join(out))["packages"] == []


def test_a_workspace_config_that_does_not_parse_exits_2(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _tree(tmp_path, {"pyproject.toml": '[project]\nname = "x"\n', "package.json": "{not json"})
    code, _out, err = _seams(root, monkeypatch, capsys, "packages", "--map")
    assert code is ExitCode.TOOL_ERROR
    assert "Seams could not read package.json" in " ".join(err)


# seams apply --package writes and updates the map in its own commit.

def _entries(root: Path) -> dict[str, dict[str, object]]:
    """Return the PACKAGES.md entries by package name."""
    return {entry["name"]: entry for entry in read_map((root / MAP_FILE).read_text(encoding="utf-8"))}


def test_apply_writes_the_map_with_the_card_use_line_in_the_package_commit(
        tmp_path: Path, monkeypatch, capsys, alone_passes) -> None:
    root = _repo(tmp_path / "shop")
    cards = json.loads("\n".join(_seams(root, monkeypatch, capsys, "packages", "--format", "json")[1]))["candidates"]
    card = next(item for item in cards if item["name"] == "src/shop/money.py")
    code, out, err = _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--json")
    assert code is ExitCode.CLEAN, err
    made = json.loads("\n".join(out))["package"]
    assert MAP_FILE in made["files"]
    entry = _entries(root)["shop-money"]
    assert entry["use"] == card["use"] == "Format and parse money amounts for display."
    assert entry["public_names"] == made["public_names"] == ["format_price", "parse_price"]
    assert entry["dependencies"] == [] and entry["folder"] == "packages/shop-money"
    assert list(_entries(root)) == [item["name"] for item in map_entries(root)]


def test_a_second_apply_updates_the_map_and_keeps_hand_edits(tmp_path: Path, monkeypatch, capsys, alone_passes) -> None:
    root = _repo(tmp_path / "shop")
    assert _seams(root, monkeypatch, capsys, "apply", "--package", "money")[0] is ExitCode.CLEAN
    path = root / MAP_FILE
    path.write_text(path.read_text(encoding="utf-8").replace(
        "Use: Format and parse money amounts for display.", "Use: Prices, as shoppers see them."), encoding="utf-8")
    _git(root, "commit", "--quiet", "-am", "Say it better")
    code, _out, err = _seams(root, monkeypatch, capsys, "apply", "--package", "src/shop/textkit")
    assert code is ExitCode.CLEAN, err
    entries = _entries(root)
    assert sorted(entries) == ["shop-money", "shop-textkit"]
    assert entries["shop-money"]["use"] == "Prices, as shoppers see them."
    assert entries["shop-textkit"]["use"] == "Clean up text for slugs and headings."


def test_a_rolled_back_apply_and_undo_leave_packages_md_as_it_was(tmp_path: Path, monkeypatch, capsys,
                                                                  alone_passes) -> None:
    root = _repo(tmp_path / "shop")
    assert _seams(root, monkeypatch, capsys, "apply", "--package", "money")[0] is ExitCode.CLEAN
    before = _files(root)
    monkeypatch.setattr(codeseams.packaging.package_apply, "standalone_check",
                        lambda *_, **__: Check(STEP, "fail", "Stood in for a failed install."))
    assert _seams(root, monkeypatch, capsys, "apply", "--package", "src/shop/textkit")[0] is ExitCode.PROBLEMS_FOUND
    assert _files(root) == before
    assert _seams(root, monkeypatch, capsys, "undo")[0] is ExitCode.CLEAN
    assert not (root / MAP_FILE).exists()


def test_the_map_modules_have_docstrings_and_short_functions() -> None:
    for name in ("package_map", "package_map_js", "package_map_file", "package_cli"):
        tree = ast.parse(source_file(name).read_text(encoding="utf-8"))
        assert ast.get_docstring(tree), name
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert node.end_lineno - node.lineno + 1 <= 40, f"{name}.{node.name}"
                assert ast.get_docstring(node), f"{name}.{node.name}"
