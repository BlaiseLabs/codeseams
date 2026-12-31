"""Test that seams check fails on a missing or stale PACKAGES.md, or a bad use line, and passes on a matching one."""

from __future__ import annotations

import json
import shutil
import socket
from pathlib import Path

import pytest
from test_package_apply import _seams
from test_package_map import WORKSPACE, _tree

import codeseams.cli
import codeseams.models
import codeseams.packaging.package_cli
from codeseams.exits import ExitCode
from codeseams.package_map.package_map_check import Reason, check_map
from codeseams.package_map.package_map_file import MAP_FILE, write_map

FIXTURES = Path(__file__).parent / "fixtures" / "package_map"
FIX_HINT = "Run seams packages --write-map to update it from the code, then fix by hand any Use line named here."


@pytest.fixture(autouse=True)
def no_model_or_network(monkeypatch):
    """Fail the test if the check loads a model or opens a socket."""
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("seams check must not call a model or the network")

    for module in (codeseams.cli, codeseams.packaging.package_cli):
        monkeypatch.setattr(module, "load_model", refuse)
    monkeypatch.setattr(codeseams.models, "load", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


def _copy(name: str, tmp_path: Path) -> Path:
    """Copy one fixture repository into the test's folder."""
    return Path(shutil.copytree(FIXTURES / name, tmp_path / name))


def _reasons(root: Path) -> dict[str, list[Reason]]:
    """Return the failing packages and their reasons."""
    return check_map(root).failures


def _edit(path: Path, old: str, new: str) -> None:
    """Replace text in a file, failing when the text is not there."""
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_a_complete_map_exits_0(tmp_path: Path, monkeypatch, capsys) -> None:
    code, out, err = _seams(_copy("complete", tmp_path), monkeypatch, capsys, "check")
    assert (code, out, err) == (ExitCode.CLEAN, ["PACKAGES.md matches the 2 packages in the code."], [])


def test_a_missing_use_line_exits_1_and_names_the_package(tmp_path: Path, monkeypatch, capsys) -> None:
    code, out, _err = _seams(_copy("missing_use", tmp_path), monkeypatch, capsys, "check")
    assert code is ExitCode.PROBLEMS_FOUND
    assert out == ["PACKAGES.md does not match the code for 1 package.", "  money. It has no Use line.", FIX_HINT]


def test_a_stale_map_exits_1_and_names_each_package_with_every_reason(tmp_path: Path, monkeypatch, capsys) -> None:
    code, out, _err = _seams(_copy("stale", tmp_path), monkeypatch, capsys, "check")
    assert code is ExitCode.PROBLEMS_FOUND
    assert out == ["PACKAGES.md does not match the code for 2 packages.",
                   ("  money. Public name round_up is in the code but not in the map. "
                   "Dependency attrs has a different version in the map."),
                   "  coupons. It has an entry in the map but is no longer a package.", FIX_HINT]


def test_rewriting_a_stale_map_makes_the_check_pass(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _copy("stale", tmp_path)
    assert _seams(root, monkeypatch, capsys, "packages", "--write-map")[0] is ExitCode.CLEAN
    assert _seams(root, monkeypatch, capsys, "check")[0] is ExitCode.CLEAN


def test_a_map_seams_just_wrote_passes_for_uv_and_npm_packages(tmp_path: Path) -> None:
    root = _tree(tmp_path, WORKSPACE)
    write_map(root)
    result = check_map(root)
    assert (result.passed, result.packages) == (True, 3)


def test_a_missing_map_prints_one_line_and_exits_1(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _copy("complete", tmp_path)
    (root / MAP_FILE).unlink()
    code, out, _err = _seams(root, monkeypatch, capsys, "check")
    assert code is ExitCode.PROBLEMS_FOUND
    assert out == [("PACKAGES.md is missing. This repository has 2 packages, so a newcomer has no map of what each one "
                   "is for. Run seams packages --write-map to write it.")]


def test_a_repository_with_no_packages_needs_no_map(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _tree(tmp_path, {"pyproject.toml": '[project]\nname = "app"\n', "app.py": "x = 1\n"})
    code, out, _err = _seams(root, monkeypatch, capsys, "check")
    assert (code, out) == (ExitCode.CLEAN, ["No workspace packages, so no package map is needed."])
    (root / MAP_FILE).write_text("# Packages\n\n## gone\n\nUse: Old.\n", encoding="utf-8")
    assert _seams(root, monkeypatch, capsys, "check")[0] is ExitCode.CLEAN


def test_a_package_added_to_the_code(tmp_path: Path) -> None:
    root = _copy("complete", tmp_path)
    _tree(root, {"packages/tax/pyproject.toml": '[project]\nname = "tax"\nversion = "0.1.0"\n'})
    assert _reasons(root) == {"tax": [Reason("added")]}


def test_a_package_removed_from_the_code(tmp_path: Path) -> None:
    root = _copy("complete", tmp_path)
    shutil.rmtree(root / "web" / "cart")
    assert _reasons(root) == {"@shop/cart": [Reason("removed")]}


def test_a_renamed_package_is_found_by_its_folder(tmp_path: Path) -> None:
    root = _copy("complete", tmp_path)
    _edit(root / "packages/money/pyproject.toml", 'name = "money"', 'name = "cash"')
    assert _reasons(root) == {"cash": [Reason("renamed", "money")]}


def test_a_renamed_package_in_a_new_folder_is_one_removed_and_one_added(tmp_path: Path) -> None:
    root = _copy("complete", tmp_path)
    (root / "web" / "cart").rename(root / "web" / "basket")
    _edit(root / "web/basket/package.json", '"@shop/cart"', '"@shop/basket"')
    assert _reasons(root) == {"@shop/basket": [Reason("added")], "@shop/cart": [Reason("removed")]}


def test_public_names_added_and_removed(tmp_path: Path) -> None:
    root = _copy("complete", tmp_path)
    _edit(root / "packages/money/src/money/__init__.py", '["fmt", "parse"]', '["fmt", "show"]')
    _edit(root / "web/cart/index.ts", "export function total", "export function count")
    assert _reasons(root) == {
        "@shop/cart": [Reason("name added", "count"), Reason("name removed", "total")],
        "money": [Reason("name added", "show"), Reason("name removed", "parse")],
    }


def test_python_dependencies_added_removed_and_changed(tmp_path: Path) -> None:
    root = _copy("complete", tmp_path)
    _edit(root / "packages/money/pyproject.toml", '["attrs>=23"]', '["attrs>=24", "babel"]')
    assert _reasons(root) == {"money": [Reason("dependency added", "babel"), Reason("dependency changed", "attrs")]}
    _edit(root / "packages/money/pyproject.toml", '["attrs>=24", "babel"]', "[]")
    assert _reasons(root) == {"money": [Reason("dependency removed", "attrs>=23")]}


def test_npm_dependencies_added_removed_and_changed(tmp_path: Path) -> None:
    root = _copy("complete", tmp_path)
    manifest = root / "web/cart/package.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {"zod": "^4.0.0", "@types/node": "^20.0.0"}
    manifest.write_text(json.dumps(data), encoding="utf-8")
    assert _reasons(root) == {"@shop/cart": [Reason("dependency added", "@types/node@^20.0.0"),
                                             Reason("dependency changed", "zod")]}
    data["dependencies"] = {}
    manifest.write_text(json.dumps(data), encoding="utf-8")
    assert _reasons(root) == {"@shop/cart": [Reason("dependency removed", "zod@^3.0.0")]}


@pytest.mark.parametrize(("use", "reason"), [
    ("Use:", Reason("use empty")),
    ("Use:    ", Reason("use empty")),
    ("Use: none", Reason("use empty")),
    ("Use: Format money\nfor display.", Reason("use multi-line")),
    ("Use: " + "x" * 121, Reason("use too long", "121")),
])
def test_invalid_use_lines(tmp_path: Path, use: str, reason: Reason) -> None:
    root = _copy("complete", tmp_path)
    _edit(root / MAP_FILE, "Use: Format and parse money amounts for display.", use)
    assert _reasons(root) == {"money": [reason]}


def test_a_use_line_of_120_characters_passes(tmp_path: Path) -> None:
    root = _copy("complete", tmp_path)
    _edit(root / MAP_FILE, "Use: Format and parse money amounts for display.", "Use:  " + "é" * 120 + "  ")
    assert check_map(root).passed


def test_a_package_with_several_faults_lists_them_all_on_one_line(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _copy("stale", tmp_path)
    _edit(root / MAP_FILE, "Use: Format and parse money amounts for display.", "Use: " + "x" * 130)
    _code, out, _err = _seams(root, monkeypatch, capsys, "check")
    assert out[1] == ("  money. Public name round_up is in the code but not in the map. Dependency attrs has a "
                      "different version in the map. Its Use line is 130 characters, over the limit of 120.")


def test_a_map_that_cannot_be_read_exits_1_with_the_reason(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _copy("complete", tmp_path)
    (root / MAP_FILE).unlink()
    (root / MAP_FILE).mkdir()
    code, out, _err = _seams(root, monkeypatch, capsys, "check")
    assert code is ExitCode.PROBLEMS_FOUND
    assert out[0].startswith("PACKAGES.md cannot be read (")


def test_a_workspace_config_that_does_not_parse_exits_2(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _copy("complete", tmp_path)
    (root / "package.json").write_text("{not json", encoding="utf-8")
    code, out, err = _seams(root, monkeypatch, capsys, "check")
    assert (code, out) == (ExitCode.TOOL_ERROR, [])
    assert "could not read package.json" in err[0]
