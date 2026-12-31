"""Test seams plan and seams plan --check on JavaScript and TypeScript projects."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path

import pytest
import tomllib

from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError, NodeMissing, find_node
from codeseams.model_rules.settings import load_settings
from codeseams.planning import plan_js
from codeseams.planning.plan import build_plan, definitions_in, write_plan
from codeseams.planning.plan_check import Module
from codeseams.planning.plan_names import valid_name
from codeseams.planning.predict import planned_layout
from codeseams.scoring.score import source_files

FIXTURE = Path(__file__).parent / "fixtures" / "js_plan"
EXPECTED = (FIXTURE / "expected_definitions.txt").read_text(encoding="utf-8").split()


@pytest.fixture
def node() -> str:
    """Return Node, or skip when this machine has none."""
    try:
        return find_node()
    except HelperError:
        pytest.skip("Node is not installed here.")


@pytest.fixture
def project(tmp_path: Path, node: str) -> Path:
    """Copy the fixture so a test may write a plan into it."""
    target = tmp_path / "project"
    shutil.copytree(FIXTURE, target)
    return target


def _write(root: Path, files: dict[str, str]) -> None:
    """Write files under *root*."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _tree_hashes(root: Path) -> dict[str, str]:
    """Hash every file except the plan file and the .seams folder."""
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.name != "seams.plan.toml" and ".seams" not in path.relative_to(root).parts
    }


def _members(plan: dict) -> list[str]:
    """Return every member the plan lists, repeats included."""
    return [member for module in plan["module"] for member in module["members"]]


class Labeller:
    """A stub plan model that names every module it is asked about, with a prefix of its own."""

    def __init__(self, prefix: str, names: list[str] | None = None) -> None:
        self.name = f"stub-{prefix}"
        self.prefix = prefix
        self.names = names

    def complete(self, messages, **_: object) -> str:
        count = messages[-1]["content"].count("'members'")
        names = self.names or [f"{self.prefix}_{index}" for index in range(count)]
        modules = [{"name": names[index % len(names)], "purpose": f"Holds part {index} of the shop."}
                   for index in range(count)]
        return json.dumps({"modules": modules})


def test_every_js_and_ts_definition_is_found_once_and_imports_are_left_out(project: Path) -> None:
    """The definitions match the fixture's list exactly. Barrels, imports, renames, tests and configs give none."""
    found = [item.identifier for item in definitions_in(project, load_settings(project))]

    assert sorted(found) == sorted(EXPECTED)
    assert len(found) == len(set(found))
    assert not any(item.startswith(("src/index.ts", "src/money/index.ts", "vite.config", "src/types.d.ts",
                                    "src/cart.test.ts")) for item in found)
    assert "src/cart.ts::price" not in found


def test_uses_follow_imports_barrels_aliases_namespaces_and_require(project: Path) -> None:
    """Edges cross files only through imports, whatever the import looks like."""
    uses = {item.identifier: item.uses for item in definitions_in(project, load_settings(project))}

    assert uses["src/cart.ts::Cart"] == {"src/log.ts::log", "src/money/format.ts::Money",
                                         "src/money/format.ts::formatPrice"}  # `.js` specifier and tsconfig alias
    assert "src/money/format.ts::Rounding" in uses["src/cart.ts::total"]  # namespace import through a barrel
    assert "src/money/format.ts::formatPrice" in uses["src/cart.ts::checkout"]  # a local rename of an import
    assert uses["src/widgets/Button.tsx::label"] == {"src/money/format.ts::formatPrice",
                                                     "src/widgets/Button.tsx::Props"}  # renamed in a barrel
    assert uses["legacy/report.js::report"] == {"legacy/greet.cjs::default", "legacy/strings.js::lower",
                                                "legacy/strings.js::upper"}
    assert uses["legacy/strings.js::lower"] == {"legacy/strings.js::upper"}  # through exports.upper
    assert uses["src/log.ts::log"] == frozenset()


def test_plan_places_each_definition_once_within_the_limit_whatever_the_model(project: Path) -> None:
    """Two runs with different stub models and the same seed give the same member sets, each within the limit."""
    _write(project, {"seams.toml": "max_module_lines = 12\n"})
    settings = load_settings(project)
    sizes = {item.identifier: item.lines for item in definitions_in(project, settings)}
    plans = []
    for model in (Labeller("first"), Labeller("second"), None):
        plan_js._READ.clear()
        plan, _ = build_plan(project, settings, model, seed=4)
        plans.append(plan)

    for plan in plans:
        assert sorted(_members(plan)) == sorted(EXPECTED)
        for module in plan["module"]:
            assert sum(sizes[member] for member in module["members"]) <= 12 or len(module["members"]) == 1
    groups = [{frozenset(module["members"]) for module in plan["module"]} for plan in plans]
    assert groups[0] == groups[1] == groups[2]
    assert len(plans[0]["module"]) > 1
    assert plans[0]["module"][0]["name"] == "first_0"


def test_model_names_are_valid_unique_module_names_and_purposes_one_sentence(project: Path) -> None:
    """Invalid, reserved and repeated names from the model fall back to safe unique names."""
    _write(project, {"seams.toml": "max_module_lines = 12\n"})
    model = Labeller("x", names=["money", "money", "default", "Bad-Name", "await"])

    plan, status = build_plan(project, load_settings(project), model, seed=4)

    assert status == "The model named and described the modules."
    names = [module["name"] for module in plan["module"]]
    assert len(names) == len(set(names))
    assert all(re.fullmatch(r"[a-z_][a-z0-9_]*", name) and valid_name(name) for name in names)
    assert not {"default", "await", "Bad-Name"} & set(names)
    assert all(len(module["purpose"]) <= 200 and module["purpose"].count(".") == 1 for module in plan["module"])


def test_plan_command_writes_documented_toml_and_changes_no_source_file(project: Path, monkeypatch, capsys) -> None:
    """With no model the plan is written with unnamed modules, and no other file changes, even with --force."""
    before = _tree_hashes(project)
    monkeypatch.chdir(project)

    assert run(["plan", "--seed", "5"]) is ExitCode.CLEAN
    out = capsys.readouterr().out
    text = (project / "seams.plan.toml").read_text(encoding="utf-8")
    plan = tomllib.loads(text)

    assert "No model is configured. Modules are unnamed and have empty purposes." in out
    assert text.startswith("# version") and "# Move a definition" in text
    assert plan["seed"] == 5 and sorted(_members(plan)) == sorted(EXPECTED)
    assert all(module["name"].startswith("unnamed_") and module["purpose"] == "" for module in plan["module"])
    assert _tree_hashes(project) == before
    written = (project / "seams.plan.toml").read_bytes()
    assert run(["plan"]) is ExitCode.TOOL_ERROR
    assert (project / "seams.plan.toml").read_bytes() == written
    assert run(["plan", "--seed", "5", "--force"]) is ExitCode.CLEAN
    assert (project / "seams.plan.toml").read_bytes() == written
    assert _tree_hashes(project) == before


def test_plan_json_shows_the_js_files_and_planned_modules(project: Path, monkeypatch, capsys) -> None:
    """Today's tree lists the JS and TS files, and the planned modules add up their definitions."""
    monkeypatch.chdir(project)

    assert run(["plan", "--json"]) is ExitCode.CLEAN
    report = json.loads(capsys.readouterr().out)

    paths = {item["path"] for item in report["layout"]["before"]["files"]}
    assert {"src/cart.ts", "src/widgets/Button.tsx", "legacy/greet.cjs"} <= paths
    sizes = {item.identifier: item.lines for item in definitions_in(project, load_settings(project))}
    assert report["layout"]["after"]["lines"] == sum(sizes.values())


def test_a_named_js_plan_passes_its_check_and_an_edited_one_fails(project: Path, monkeypatch, capsys) -> None:
    """After the developer names the modules the check passes. Dropping, doubling or inventing a member fails it."""
    monkeypatch.chdir(project)
    plan, _ = build_plan(project, load_settings(project), None, seed=0)
    for index, module in enumerate(plan["module"], 1):
        module.update(name=f"shop_part_{index}", purpose=f"Runs part {index} of the shop.")
    write_plan(project / "seams.plan.toml", plan)

    assert run(["plan", "--check"]) is ExitCode.PROBLEMS_FOUND
    out = capsys.readouterr().out
    assert "is missing" not in out and "is duplicated" not in out and "is unknown" not in out
    assert out.count("cannot move") == 2 and "It has 2 problems" in out

    members = plan["module"][0]["members"]
    dropped = members.pop(0)
    members.extend(["src/log.ts::log", "src/log.ts::gone"])
    write_plan(project / "seams.plan.toml", plan)
    assert run(["plan", "--check"]) is ExitCode.PROBLEMS_FOUND
    out = capsys.readouterr().out
    for expected in (f"{dropped} is missing", "src/log.ts::gone is unknown", "src/log.ts::log is duplicated"):
        assert expected in out


def test_the_check_finds_a_new_import_cycle_between_js_modules(tmp_path: Path, node: str, monkeypatch, capsys) -> None:
    """Putting a.ts::a and c.ts::c together while b.ts::b sits between them makes a loop the code does not have."""
    _write(tmp_path, {
        "a.ts": 'import { b } from "./b";\nexport function a() {\n  return b();\n}\n',
        "b.ts": 'import { c } from "./c";\nexport function b() {\n  return c();\n}\n',
        "c.ts": "export function c() {\n  return 1;\n}\n",
        "seams.plan.toml": 'version = 1\nseed = 0\n\n[[module]]\nname = "ends"\npurpose = "Holds the ends."\n'
                           'members = ["a.ts::a", "c.ts::c"]\n\n[[module]]\nname = "middle"\n'
                           'purpose = "Holds the middle."\nmembers = ["b.ts::b"]\n',
    })
    monkeypatch.chdir(tmp_path)

    assert run(["plan", "--check"]) is ExitCode.PROBLEMS_FOUND
    assert "New import cycle ends -> middle -> ends." in capsys.readouterr().out


def test_an_unparsable_js_file_is_left_out_and_named(tmp_path: Path, node: str, monkeypatch, capsys) -> None:
    """A file the parser rejects places nothing, and the check names it with the line of the error."""
    _write(tmp_path, {"ok.js": "function ok() {\n  return 1;\n}\n", "broken.ts": "const a = 1;\nfunction (\n"})
    monkeypatch.chdir(tmp_path)

    assert run(["plan"]) is ExitCode.CLEAN
    assert _members(tomllib.loads((tmp_path / "seams.plan.toml").read_text())) == ["ok.js::ok"]
    capsys.readouterr()
    run(["plan", "--check"])
    assert "Warning. broken.ts cannot be parsed (line 2)" in capsys.readouterr().err


def test_a_planned_ts_module_is_a_ts_file_in_the_prediction(project: Path) -> None:
    """The prediction's planned file list names a TypeScript module with the .ts suffix its members have."""
    settings = load_settings(project)
    definitions = definitions_in(project, settings)
    modules = [Module("pricing", "Formats prices.", ("src/money/format.ts::formatPrice", "src/money/format.ts::Money")),
               Module("rest", "Holds the rest.", tuple(item for item in EXPECTED if "formatPrice" not in item
                                                       and "::Money" not in item and item.startswith("src/")))]

    planned, home = planned_layout(list(source_files(project)), definitions, modules)

    assert home["src/money/format.ts::formatPrice"] == "src/money/pricing.ts"
    assert "src/money/pricing.ts" in {file.path for file in planned}


def test_apply_of_a_js_plan_with_no_node_says_to_install_it_and_changes_nothing(
    project: Path, monkeypatch, capsys,
) -> None:
    """Moving JS and TS code needs Node, so with none apply exits 2, names Node and leaves every file alone."""
    import codeseams.applying.apply_cli

    monkeypatch.chdir(project)
    run(["plan"])
    path = project / "seams.plan.toml"
    text = re.sub(r'name = "unnamed_(\d+)"\npurpose = ""', r'name = "shop_part_\1"\npurpose = "Runs a part."',
                  path.read_text(encoding="utf-8"))
    path.write_text(text, encoding="utf-8")
    before = _tree_hashes(project)
    capsys.readouterr()

    def no_node() -> str:
        raise NodeMissing("This project has JavaScript or TypeScript files, and reading them needs Node 18 or newer.")

    monkeypatch.setattr(codeseams.applying.apply_cli, "find_node", no_node)

    assert run(["apply"]) is ExitCode.TOOL_ERROR
    err = capsys.readouterr().err
    assert "needs Node 18 or newer" in err and "Nothing was changed." in err
    assert _tree_hashes(project) == before and path.read_text(encoding="utf-8") == text


def _fake_node(tmp_path: Path) -> tuple[Path, Path]:
    """Return a stand-in Node that leaves a mark when started, and the mark's path."""
    mark = tmp_path / "node-started"
    script = tmp_path / "fake-node"
    script.write_text(f"#!/bin/sh\ntouch '{mark}'\necho not json\n")
    script.chmod(0o755)
    return script, mark


@pytest.mark.skipif(os.name == "nt", reason="The stand-in Node is a shell script.")
def test_planning_a_python_project_never_starts_node(tmp_path: Path, monkeypatch, capsys) -> None:
    """Plan and check a Python project without Node. A JS file starts it, and a failed helper stops with exit 2."""
    _write(tmp_path / "project", {"app.py": "def first():\n    return 1\n"})
    node, mark = _fake_node(tmp_path)
    monkeypatch.setenv("SEAMS_NODE", str(node))
    monkeypatch.chdir(tmp_path / "project")

    assert run(["plan"]) is ExitCode.CLEAN
    run(["plan", "--check"])
    assert not mark.exists()

    written = (tmp_path / "project" / "seams.plan.toml").read_bytes()
    _write(tmp_path / "project", {"web/page.js": "function show() {}\n"})
    capsys.readouterr()
    assert run(["plan", "--force"]) is ExitCode.TOOL_ERROR
    assert mark.exists() and "JavaScript helper failed" in capsys.readouterr().err
    assert (tmp_path / "project" / "seams.plan.toml").read_bytes() == written
    assert run(["plan", "--check"]) is ExitCode.TOOL_ERROR


def test_without_node_js_files_are_left_out_of_the_plan_with_one_warning(tmp_path: Path, monkeypatch, capsys) -> None:
    """A Python project with a stray script still gets a plan with no Node, and says once what it left out."""
    _write(tmp_path, {"app.py": "def first():\n    return 1\n", "static/page.js": "function show() {}\n"})

    def missing() -> str:
        raise NodeMissing("Reading them needs Node 18 or newer.")

    monkeypatch.setattr("codeseams.js_files.js_helper.find_node", missing)
    monkeypatch.chdir(tmp_path)

    assert run(["plan"]) is ExitCode.CLEAN
    err = capsys.readouterr().err
    assert err.count("Left out 1 JavaScript or TypeScript files from the plan.") == 1 and "Node 18" in err
    assert _members(tomllib.loads((tmp_path / "seams.plan.toml").read_text())) == ["app.py::first"]
