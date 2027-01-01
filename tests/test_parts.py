"""Seams' own small packages stay small packages. Each needs only what it lists, and the main package carries them all."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from own_source import ROOT

from codeseams.model_rules.settings import load_settings
from codeseams.package_map.package_text import NO_DESCRIPTION
from codeseams.package_map.workspace_toml import read
from codeseams.packaging.package_index import STDLIB, build_index, references

PARTS = sorted(path.parent for path in (ROOT / "packages").glob("*/pyproject.toml"))
MAIN = read((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def index():
    return build_index(ROOT, load_settings(ROOT))


def _needs(part: Path) -> tuple[dict, set[str]]:
    project = read((part / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    return project, {item.replace("[", " ").replace(">", " ").replace(";", " ").split()[0] for item in project["dependencies"]}


def test_there_are_five_and_the_main_package_carries_each() -> None:
    assert [part.name for part in PARTS] == [
        "codeseams-js-files", "codeseams-models", "codeseams-moves", "codeseams-package-map", "codeseams-split"]
    build = MAIN["tool"]["hatch"]["build"]
    for part in PARTS:
        assert f"packages/{part.name}/src/codeseams" in build["targets"]["wheel"]["packages"]
        assert f"packages/{part.name}/src" in build["dev-mode-dirs"] and f"packages/{part.name}/src" in MAIN["tool"]["pytest"]["ini_options"]["pythonpath"]


@pytest.mark.parametrize("part", PARTS, ids=lambda part: part.name)
def test_a_part_needs_only_what_it_lists(part: Path, index) -> None:
    project, listed = _needs(part)
    files = [path for path in index.trees if path.startswith(f"packages/{part.name}/src/")]
    assert files and project["description"] != NO_DESCRIPTION
    for path in files:
        for ref in references(index, path):
            if ref.target:
                assert index.package_of(ref.target) in {part.name, *listed}, f"{path} uses {ref.target}"
            else:
                assert ref.external in STDLIB | {"tomllib"} | listed, f"{path} uses {ref.external}"
    main = {item.replace(">", " ").split()[0] for item in MAIN["project"]["dependencies"]}
    assert {item for item in listed if not item.startswith("codeseams-")} <= main


@pytest.mark.parametrize("part", PARTS, ids=lambda part: part.name)
def test_a_part_loads_with_only_the_parts_it_lists(part: Path) -> None:
    folders, todo = [], [part.name]
    while todo:
        name = todo.pop()
        folders.append(ROOT / "packages" / name / "src")
        todo += [item for item in _needs(ROOT / "packages" / name)[1] if item.startswith("codeseams-")]
    top = folders[0]
    modules = [".".join(path.relative_to(top).with_suffix("").parts).removesuffix(".__init__") for path in top.rglob("*.py")]
    outside = [path for path in sys.path if path.endswith("site-packages")]
    code = f"import importlib, sys\nsys.path[:0] = {list(map(str, folders))!r}\nsys.path += {outside!r}\n[importlib.import_module(m) for m in {modules!r}]"
    ran = subprocess.run([sys.executable, "-S", "-I", "-c", code], capture_output=True, text=True, check=False)
    assert ran.returncode == 0, ran.stderr
