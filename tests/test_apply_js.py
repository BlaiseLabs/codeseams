"""Test that seams apply moves JavaScript and TypeScript code with the ts-morph helper, one commit per module."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from test_apply import (  # noqa: F401  (git_identity is autouse and no_model_or_network is asked for by name)
    _apply,
    _git,
    _plan,
    _repo,
    _state,
    _tree,
    git_identity,
    no_model_or_network,
)

from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError, find_node
from codeseams.js_files.js_paths import SpecifierResolver

ROOT = Path(__file__).parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
TS_FIXTURE = FIXTURES / "js_move"
JS_FIXTURE = FIXTURES / "js_move_plain"
TS_MORPH = ROOT / "js" / "node_modules" / "ts-morph" / "dist" / "ts-morph.js"
PASSING_PROOF = '[proof]\ntest_command = "node -e 0"\n'


@pytest.fixture(autouse=True)
def node(monkeypatch) -> str:
    """Put Node on the PATH for the fixtures' own test commands, or skip when this machine has none."""
    try:
        found = find_node()
    except HelperError:
        pytest.skip("Node is not installed here.")
    monkeypatch.setenv("PATH", f"{Path(found).parent}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("SEAMS_TS_MORPH", str(TS_MORPH))
    return found


def _fixture_repo(tmp_path: Path, fixture: Path, name: str = "project") -> Path:
    """Make a repository from a JS move fixture, with its plan beside it uncommitted."""
    return _repo(tmp_path / name, fixture / "before", fixture / "seams.plan.toml")


def _expected(fixture: Path) -> dict[str, bytes]:
    """Return every file of a fixture's expected tree with its bytes."""
    folder = fixture / "expected"
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in sorted(folder.rglob("*"))
            if path.is_file()}


def _commit_files(root: Path, start: str) -> list[list[str]]:
    """Return the files each commit after *start* changed, oldest first."""
    commits = _git(root, "rev-list", "--reverse", f"{start}..HEAD").split()
    return [sorted(_git(root, "show", "--name-only", "--format=", commit).split()) for commit in commits]


# Criterion 4. Aliases still use an alias, barrels point at the new place, and a JS project with no tsconfig works.

def test_typescript_fixture_gives_the_expected_tree_byte_for_byte(tmp_path: Path, monkeypatch, capsys) -> None:
    """The TS fixture with a paths alias, barrels, a .js specifier and a CRLF file ends as the expected tree."""
    root = _fixture_repo(tmp_path, TS_FIXTURE)

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, err
    assert _tree(root, "HEAD") == _expected(TS_FIXTURE)
    assert "  pass     tests            node typecheck.mjs exited 0 before and after the moves." in out
    assert any(line.startswith("  pass     syntax trees     7 moved definitions") for line in out)
    assert any(line.startswith("  pass     old imports") for line in out)
    assert any(line.startswith("  pass     cycles") for line in out)


def test_alias_imports_still_use_an_alias_that_resolves_to_the_moved_file(tmp_path: Path, monkeypatch, capsys) -> None:
    """report.ts imported priceWithTax through @/catalog, and now imports it through @/pricing."""
    root = _fixture_repo(tmp_path, TS_FIXTURE)

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, err
    report = (root / "src/report.ts").read_text(encoding="utf-8")
    assert 'import { priceWithTax, type Item } from "@/pricing";' in report
    files = {path.relative_to(root).as_posix() for path in root.rglob("*.ts")}
    assert SpecifierResolver(root, files).resolve("src/report.ts", "@/pricing") == "src/pricing.ts"


def test_barrel_re_exports_point_at_the_new_place(tmp_path: Path, monkeypatch, capsys) -> None:
    """`export * from` gains the new file and `export { x } from` names the file x moved to."""
    root = _fixture_repo(tmp_path, TS_FIXTURE)

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, err
    barrel = (root / "src/index.ts").read_text(encoding="utf-8").splitlines()
    assert 'export * from "./pricing";' in barrel and 'export * from "./catalog";' in barrel
    assert 'export { slug } from "./search";' in barrel and 'export { title } from "./text";' in barrel


def test_javascript_project_with_no_tsconfig_moves_and_runs_the_same(tmp_path: Path, monkeypatch, capsys) -> None:
    """With no tsconfig or jsconfig, imports become relative paths with the .js extension Node needs."""
    root = _fixture_repo(tmp_path, JS_FIXTURE)
    assert not (root / "tsconfig.json").exists() and not (root / "jsconfig.json").exists()

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, err
    assert _tree(root, "HEAD") == _expected(JS_FIXTURE)
    assert "  pass     output commands  1 command gave the same stdout and exit code before and after " \
           "(node main.js)." in out
    barrel = (root / "lib/index.js").read_text(encoding="utf-8")
    assert 'export * from "./tax.js";' in barrel and 'export { withTax as priceWithTax } from "./tax.js";' in barrel
    assert subprocess.run(["node", "main.js"], cwd=root, capture_output=True, encoding="utf-8",
                          check=True).stdout == "total 4.44, with ten off 4.00\n"


# Criteria 1 and 2. No model, the same tree twice, a new branch from HEAD and one commit per module.

def test_js_apply_needs_no_model_and_two_runs_give_identical_trees(
    tmp_path: Path, monkeypatch, capsys, no_model_or_network,  # noqa: F811
) -> None:
    """With sockets refused and no model, two applies of one plan give the same git tree hash."""
    first = _fixture_repo(tmp_path, TS_FIXTURE, "first")
    second = _fixture_repo(tmp_path, TS_FIXTURE, "second")

    one = _apply(first, monkeypatch, capsys)
    two = _apply(second, monkeypatch, capsys)

    assert one[0] is ExitCode.CLEAN and two[0] is ExitCode.CLEAN, (one[2], two[2])
    assert "Model calls: 0. Tokens: 0. Cost: 0." in one[1]
    assert _git(first, "rev-parse", "HEAD^{tree}") == _git(second, "rev-parse", "HEAD^{tree}")


def test_js_plan_with_six_modules_gives_six_commits_each_with_only_its_moves(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """Each commit holds its module's moved code and the import rewrites that move caused, nothing else."""
    root = _fixture_repo(tmp_path, TS_FIXTURE)
    start = _git(root, "rev-parse", "HEAD").strip()

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, err
    assert _git(root, "rev-parse", "main").strip() == start
    assert _git(root, "merge-base", "main", "HEAD").strip() == start
    assert _commit_files(root, start) == [
        ["src/catalog.ts", "src/cli.ts", "src/index.ts", "src/pricing.ts", "src/report.ts"],
        ["src/catalog.ts", "src/cli.ts", "src/index.ts", "src/search.ts", "src/text.ts"],
        [], [], [], [],
    ]


# Criterion 5. A dirty tree is refused with nothing changed, for JS too.

def test_js_apply_refuses_a_dirty_tree_and_changes_nothing(tmp_path: Path, monkeypatch, capsys) -> None:
    """An uncommitted edit stops apply before Node starts or any branch is made."""
    root = _fixture_repo(tmp_path, JS_FIXTURE)
    money = root / "lib/money.js"
    money.write_text(money.read_text(encoding="utf-8") + "// Edited.\n", encoding="utf-8")
    before = _state(root)

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert any("uncommitted changes (lib/money.js)" in line for line in err)
    assert _state(root) == before


# Criterion 6. A reference the mover cannot rewrite stops it and the apply rolls back.

def _five_modules(root: Path, trouble: str) -> Path:
    """Make a repository of five one-function files and a plan of five modules, the third with *trouble* beside it."""
    files = {"package.json": '{"type": "module"}\n', "seams.toml": PASSING_PROOF, "lib/caller.js": trouble}
    modules = []
    for number in range(1, 6):
        files[f"lib/part{number}.js"] = f"export function work{number}() {{\n  return {number};\n}}\n"
        modules.append((f"moved{number}", f"Holds work {number}.", [f"lib/part{number}.js::work{number}"]))
    modules.append(("caller", "Calls the parts.", ["lib/caller.js::call"]))
    return _repo(root, files, _plan(*modules))


@pytest.mark.parametrize(("trouble", "module", "said"), [
    ('export async function call() {\n  return (await import("./part3.js")).work3();\n}\n', 3,
     "lib/caller.js line 2 loads lib/part3.js with import(), which the mover does not rewrite."),
    ('export const call = () => "./part3.js";\n', 3,
     'lib/caller.js line 1 names lib/part3.js in the string "./part3.js", which the mover does not rewrite.'),
    ('import * as part from "./part3.js";\n\nexport function call() {\n  return part["work3"]();\n}\n', 3,
     "lib/caller.js line 4 names work3 in a string next to its old module lib/part3.js."),
    ("export async function call(name) {\n  return import(name);\n}\n", 1,
     "lib/caller.js line 2 imports a module by a name known only when it runs."),
])
def test_unrewritable_reference_stops_the_mover_and_rolls_back(
    tmp_path: Path, monkeypatch, capsys, trouble: str, module: int, said: str,
) -> None:
    """The check lists the module the reference blocks with file, line and module, and apply changes nothing.

    A literal reference to part3.js blocks module 3 of 5. An import by a runtime name could load any file, so it
    blocks the first module. Either way the starting branch is as it was and the partial work is kept.
    """
    root = _five_modules(tmp_path / "parts", trouble)
    start = _git(root, "rev-parse", "HEAD").strip()
    head, branch, _, status, files = _state(root)

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    text = " ".join(out)
    assert said in text and f"moved{module}" in text and "cannot move." in text
    assert "seams apply moved nothing." in " ".join(err)
    after = _state(root)
    assert (after[0], after[1], after[3], after[4]) == (head, branch, status, files)
    assert _git(root, "rev-parse", "HEAD").strip() == start
    assert not _git(root, "branch", "--list", "seams/failed-*").strip()


# Python repos never start Node.

def test_python_apply_never_starts_node(tmp_path: Path, monkeypatch, capsys) -> None:
    """A Python plan moves and proves with a Node that leaves a mark when started, and the mark never appears."""
    mark = tmp_path / "node-started"
    fake = tmp_path / "fake-node"
    fake.write_text(f"#!/bin/sh\ntouch '{mark}'\nexit 1\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("SEAMS_NODE", str(fake))
    py_fixture = FIXTURES / "py_move"
    root = _repo(tmp_path / "store", py_fixture / "before", py_fixture / "seams.plan.toml")

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, err
    assert not mark.exists()
