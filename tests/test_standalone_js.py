"""Test the standalone-install step for JS and TS: npm pack, install the tarball into an empty project, run the tests."""

from __future__ import annotations

import ast
import json
import tempfile
import time
from pathlib import Path

import pytest
from own_source import source_file
from test_package_apply import _files, _git, _recording_proxy, _seams, clean_git  # noqa: F401
from test_package_apply_js import SHOP, _repo, node  # noqa: F401  (node puts Node on the PATH for every test)
from test_standalone import _alive

import codeseams.packaging.package_apply
from codeseams.exits import ExitCode
from codeseams.proving.proof import Check
from codeseams.proving.proof_standalone import NO_TESTS, OFFLINE, STEP, TIMEOUT
from codeseams.proving.proof_standalone_js import JsTarget, js_standalone_check

ROOT = Path(__file__).parents[1]
TEXTKIT_TEST = "packages/shop-textkit/src/textkit/__tests__/clean.test.ts"


@pytest.fixture
def scratch_temp(tmp_path: Path, monkeypatch) -> Path:
    """Send every temp folder to one place, so a test can see that the step deleted its project."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def _left_behind(folder: Path) -> list[str]:
    """Return the standalone projects still in the temp folder."""
    return sorted(path.name for path in folder.glob("seams-standalone-*"))


def _marker_test(marker: Path, imports: str = 'import { slugify } from "../clean.ts";', depth: int = 3,
                 name: str = "shop-textkit") -> str:
    """Return a node:test file that records where it ran, what the project installed and where its own name leads."""
    ups = ", ".join(['".."'] * depth)
    return "\n".join([
        'import test from "node:test";', 'import { appendFileSync, existsSync, readdirSync } from "node:fs";',
        'import { dirname, resolve } from "node:path";', 'import { fileURLToPath } from "node:url";', imports, "",
        "const here = fileURLToPath(import.meta.url);",
        'test("records where it runs", () => {',
        f"  const installed = resolve(dirname(here), {ups});",
        '  const modules = resolve(installed, "..", "..", "node_modules");',
        '  const listed = existsSync(modules) ? readdirSync(modules).filter((name) => !name.startsWith(".")) : null;',
        "  let self = null;",
        f'  try {{ self = fileURLToPath(import.meta.resolve("{name}")); }} catch {{ self = null; }}',
        f"  appendFileSync({json.dumps(str(marker))}, JSON.stringify({{ here, listed, self, cwd: process.cwd() }}) + \"\\n\");",
        "});", ""])


def _standalone_runs(marker: Path) -> list[dict]:
    """Return the marker lines written from a standalone project."""
    lines = marker.read_text(encoding="utf-8").splitlines() if marker.is_file() else []
    return [run for run in map(json.loads, lines) if "seams-standalone-" in run["here"]]


def _report(out: list[str]) -> dict:
    """Parse the JSON apply report and return its standalone-install check."""
    return next(check for check in json.loads("\n".join(out))["proof"]["checks"] if check["check"] == STEP)


def _rolled_back(root: Path, before: tuple[str, dict[str, bytes]]) -> str:
    """Assert apply left the checkout as it was, and return the one failed branch it kept."""
    assert (_git(root, "rev-parse", "HEAD"), _files(root)) == before
    assert _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    kept = [line.strip() for line in _git(root, "branch", "--list", "seams/failed-*").splitlines()]
    assert len(kept) == 1
    return kept[0]


# Criterion 1. npm pack, the tarball into an empty project, the moved tests against the installed copy.

def test_apply_packs_the_package_installs_it_alone_and_runs_its_moved_tests_against_the_installed_copy(
        tmp_path: Path, monkeypatch, capsys, scratch_temp) -> None:
    marker = tmp_path / "runs.jsonl"
    root = _repo(tmp_path / "shop", {"src/textkit/__tests__/alone.test.ts": _marker_test(marker)})
    code, out, err = _seams(root, monkeypatch, capsys, "apply", "--json", "--package", "src/textkit")
    assert code is ExitCode.CLEAN, err
    step = _report(out)
    assert step["status"] == "pass", step["evidence"]
    assert (step["tests_run"], step["tests_passed"]) == (2, 2)
    assert step["evidence"].startswith("The package packed and installed alone, and its tests passed against the "
                                       "installed copy with Node's test runner.")
    assert step["seconds"] > 0 and step["evidence"].endswith(f"2 tests ran, 2 passed, in {step['seconds']:.1f} s.")
    [run] = _standalone_runs(marker)
    installed = str(scratch_temp.resolve()) + "/seams-standalone-"
    assert run["here"].startswith(installed) and not run["here"].startswith(str(root.resolve()))
    assert run["here"].endswith("/project/installed/shop-textkit/src/textkit/__tests__/alone.test.ts")
    # The empty project holds the package alone, and the package's own name leads to the installed copy.
    assert run["listed"] == []
    assert run["self"].endswith("/project/installed/shop-textkit/src/index.ts") and run["self"].startswith(installed)
    # Other repository code still imports the package through the old paths, and that is allowed.
    assert '"./textkit/clean.ts"' in (root / "src/orders.ts").read_text(encoding="utf-8")
    assert step["offending_imports"] == [] and step["failing_tests"] == []
    assert _left_behind(scratch_temp) == []


def _package(root: Path, files: dict[str, str] | None = None, dependencies: dict[str, str] | None = None,
             root_manifest: dict | None = None) -> Path:
    """Make a repository holding src/cart.ts and the npm package shop-money, for calling the step directly."""
    manifest = {"name": "shop-money", "version": "0.1.0", "private": True, "type": "module",
                "main": "./src/index.ts", "types": "./src/index.ts", "exports": {".": "./src/index.ts"},
                "dependencies": dependencies or {}}
    tree = {"package.json": json.dumps(root_manifest or {"name": "shop", "private": True, "type": "module",
                                                         "workspaces": ["packages/*"]}),
            "src/cart.ts": "export const LABEL = 'cart';\n",
            "packages/shop-money/package.json": json.dumps(manifest, indent=2),
            "packages/shop-money/src/index.ts": 'export { round } from "./money.ts";\n',
            "packages/shop-money/src/money.ts": "export function round(cents: number): number {\n"
                                                "  return Math.round(cents);\n}\n",
            **(files or {})}
    for name, text in tree.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


MONEY = JsTarget("packages/shop-money", "shop-money")
PASSING = {"packages/shop-money/src/money.test.ts": ('import { round } from "./money.ts";\n\n'
                                                     'if (round(1.4) !== 1) {\n  throw new Error("round");\n}\n')}


def test_declared_dependencies_come_from_the_npm_cache_and_nothing_else_is_installed(
        tmp_path: Path, monkeypatch, npm_cache, scratch_temp) -> None:
    server, seen = _recording_proxy()
    address = f"http://127.0.0.1:{server.getsockname()[1]}"
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "npm_config_proxy", "npm_config_https_proxy"):
        monkeypatch.setenv(key, address)
    marker = tmp_path / "runs.jsonl"
    imports = 'import pad from "tiny-pad";\nimport { round } from "shop-money";\npad(String(round(1.4)));'
    files = {"packages/shop-money/src/__tests__/alone.test.ts": _marker_test(marker, imports, 2, "shop-money")}
    work = _package(tmp_path / "repo", files, {"tiny-pad": "^1.0.0"})
    check = js_standalone_check(work, MONEY)
    assert check.status == "pass", check.evidence
    [run] = _standalone_runs(marker)
    assert run["listed"] == ["tiny-pad"]
    assert run["self"].endswith("/project/installed/shop-money/src/index.ts")
    server.close()
    assert seen == []
    assert _left_behind(scratch_temp) == []


# Criteria 2 and 3. Repository code imported from inside the package fails the step, and apply rolls back.

def test_a_moved_test_that_imports_repository_code_fails_the_step_and_apply_rolls_back(
        tmp_path: Path, monkeypatch, capsys, scratch_temp) -> None:
    leaky = ('import { slugify } from "../clean.ts";\nimport { same } from "../../../tests/helpers.ts";\n\n'
             'same(slugify("A b"), "a-b");\n')
    root = _repo(tmp_path / "shop", {"src/textkit/__tests__/clean.test.ts": leaky})
    before = (_git(root, "rev-parse", "HEAD"), _files(root))
    code, out, err = _seams(root, monkeypatch, capsys, "apply", "--package", "src/textkit")
    assert code is ExitCode.PROBLEMS_FOUND
    assert "The proof failed at standalone-install." in " ".join(err)
    row = next(line for line in out if STEP in line)
    assert row.split()[:2] == ["fail", STEP]
    assert f"Offending import: ../../../../../tests/helpers.ts in {TEXTKIT_TEST} line 2." in row
    kept = _rolled_back(root, before)
    # The move itself respelled the import for the new place. It still reaches outside the package.
    assert 'from "../../../../../tests/helpers.ts";' in _git(root, "show", f"{kept}:{TEXTKIT_TEST}")
    proof = json.loads((root / ".seams" / "proof.json").read_text(encoding="utf-8"))
    assert proof["checks"][-1]["check"] == STEP and proof["checks"][-1]["status"] == "fail"
    assert _left_behind(scratch_temp) == []


TSCONFIG = json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/*"]}}})


@pytest.mark.parametrize(("files", "offending"), [
    ({"packages/shop-money/src/money.ts": 'import { LABEL } from "../../../src/cart.ts";\nexport const round = '
                                          "(cents: number): number => Math.round(cents) + LABEL.length * 0;\n"},
     ["../../../src/cart.ts in packages/shop-money/src/money.ts line 1"]),
    ({"tsconfig.json": TSCONFIG, "packages/shop-money/src/money.ts": (
        "export async function label(): Promise<string> {\n  const cart = await import(\"@/cart.ts\");\n"
        "  return cart.LABEL;\n}\nexport const round = (cents: number): number => Math.round(cents);\n")},
     ["@/cart.ts in packages/shop-money/src/money.ts line 2"]),
    ({"packages/shop-money/src/money.test.ts": 'import "shop";\nimport { round } from "./money.ts";\nround(1);\n'},
     ["shop in packages/shop-money/src/money.test.ts line 1"]),
])
def test_imports_of_repository_code_are_found_without_installing(tmp_path: Path, scratch_temp, files,
                                                                 offending) -> None:
    check = js_standalone_check(_package(tmp_path, {**PASSING, **files}), MONEY)
    assert check.status == "fail" and check.evidence.startswith("The package imports repository code")
    assert check.facts["offending_imports"] == offending
    assert _left_behind(scratch_temp) == []


def test_an_import_only_found_at_run_time_fails_in_the_empty_project(tmp_path: Path) -> None:
    dynamic = {"packages/shop-money/src/money.test.ts": 'const name = ["sh", "op"].join("");\nawait import(name);\n'}
    check = js_standalone_check(_package(tmp_path, dynamic), MONEY)
    assert check.status == "fail", check.evidence
    assert check.facts["offending_imports"] == ["shop (not importable outside the repository)"]
    assert check.facts["failing_tests"] == ["packages/shop-money/src/money.test.ts"]


# Criterion 4. No moved tests fails unless --no-tests-ok.

def test_no_moved_tests_fails_and_rolls_back_unless_no_tests_ok_is_given(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path / "shop")
    before = (_git(root, "rev-parse", "HEAD"), _files(root))
    code, out, _ = _seams(root, monkeypatch, capsys, "apply", "--json", "--package", "money")
    assert code is ExitCode.PROBLEMS_FOUND
    step = json.loads("\n".join(out))["proof"]["checks"][-1]
    assert (step["check"], step["status"]) == (STEP, "fail")
    assert step["evidence"].startswith(f"{NO_TESTS}.") and (step["tests_run"], step["tests_passed"]) == (0, 0)
    _rolled_back(root, before)
    code, out, err = _seams(root, monkeypatch, capsys, "apply", "--json", "--package", "money", "--no-tests-ok")
    assert code is ExitCode.CLEAN, err
    step = _report(out)
    assert step["status"] == "pass" and (step["tests_run"], step["tests_passed"]) == (0, 0)
    assert step["evidence"].startswith(f"The package packed, installed and imported alone. Passed with {NO_TESTS}")


# Criterion 5. Dependencies come from npm's cache. A cache miss is skipped offline, which fails.

def test_a_dependency_npm_cannot_find_offline_is_skipped_offline_and_fails_the_proof(
        tmp_path: Path, monkeypatch, capsys, scratch_temp) -> None:
    server, seen = _recording_proxy()
    address = f"http://127.0.0.1:{server.getsockname()[1]}"
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "npm_config_proxy", "npm_config_https_proxy"):
        monkeypatch.setenv(key, address)
    files = {"package.json": SHOP["package.json"].replace('"type": "module"',
                                                          '"type": "module",\n  "dependencies": {"left-pad": "^1.3.0"}'),
             "src/money.ts": 'import type { Pad } from "left-pad";\nexport type Padded = Pad;\n' + SHOP["src/money.ts"]}
    root = _repo(tmp_path / "shop", files)
    before = (_git(root, "rev-parse", "HEAD"), _files(root))
    code, out, err = _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")
    assert code is ExitCode.PROBLEMS_FOUND, out
    assert "The proof failed at standalone-install." in " ".join(err)
    row = next(line for line in out if STEP in line)
    assert row.startswith(f"  {OFFLINE} {STEP} npm could not find left-pad in its cache")
    assert "Fill the cache once with the network on, for example with npm cache add left-pad" in row
    _rolled_back(root, before)
    server.close()
    assert seen == []
    assert _left_behind(scratch_temp) == []


def test_any_other_install_error_fails_with_npms_words_not_offline(tmp_path: Path, npm_cache) -> None:
    check = js_standalone_check(_package(tmp_path, PASSING, {"tiny-pad": "^9.0.0"}), MONEY)
    assert check.status == "fail"
    assert check.evidence.startswith("npm install exited 1. npm error code ETARGET")
    assert "No matching version found for tiny-pad@^9.0.0" in check.evidence


def test_without_npm_the_step_fails_and_says_why(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(codeseams.proving.proof_standalone_js, "npm_command", lambda: None)
    check = js_standalone_check(_package(tmp_path, PASSING), MONEY)
    assert check.status == "fail" and check.evidence.startswith("npm is not installed")


# Criterion 6. 300 seconds, then a failure. The project goes either way. Counts, duration and what broke.

def test_the_time_limit_is_300_seconds_and_running_past_it_fails_and_deletes_the_project(
        tmp_path: Path, scratch_temp) -> None:
    assert TIMEOUT == 300
    pid_file = tmp_path / "pid"
    slow = {"packages/shop-money/src/money.test.ts": (
        f'import {{ writeFileSync }} from "node:fs";\nwriteFileSync({json.dumps(str(pid_file))}, String(process.pid));\n'
        "await new Promise((done) => setTimeout(done, 120000));\n")}
    started = time.monotonic()
    check = js_standalone_check(_package(tmp_path / "repo", slow), MONEY, timeout=6)
    assert check.status == "fail" and check.evidence.startswith("timed out after 6 s.")
    assert time.monotonic() - started < 30
    assert _left_behind(scratch_temp) == []
    pid = int(pid_file.read_text(encoding="utf-8"))
    for _ in range(50):
        if not _alive(pid):
            break
        time.sleep(0.1)
    assert not _alive(pid)


def test_a_test_that_fails_against_the_installed_copy_is_named_with_the_counts_and_apply_rolls_back(
        tmp_path: Path, monkeypatch, capsys, scratch_temp) -> None:
    # This test leans on a file of the repository, so it passes there and fails once the package stands alone.
    leaning = ('import { readFileSync } from "node:fs";\n\n'
               'readFileSync(new URL("../../../check.mjs", import.meta.url));\n')
    root = _repo(tmp_path / "shop", {"src/textkit/__tests__/repo.test.ts": leaning})
    before = (_git(root, "rev-parse", "HEAD"), _files(root))
    code, out, _ = _seams(root, monkeypatch, capsys, "apply", "--json", "--package", "src/textkit")
    assert code is ExitCode.PROBLEMS_FOUND
    step = json.loads("\n".join(out))["proof"]["checks"][-1]
    assert (step["check"], step["status"]) == (STEP, "fail")
    assert (step["tests_run"], step["tests_passed"]) == (2, 1)
    failing = "packages/shop-textkit/src/textkit/__tests__/repo.test.ts"
    assert step["failing_tests"] == [failing]
    assert step["evidence"].startswith("Tests failed against the installed copy.")
    assert f"Failing test: {failing}." in step["evidence"]
    assert f"2 tests ran, 1 passed, in {step['seconds']:.1f} s." in step["evidence"]
    _rolled_back(root, before)
    assert _left_behind(scratch_temp) == []


# The developer's own runner. vitest or jest from the package or the root, installed from npm's cache.

@pytest.mark.parametrize("runner", ["vitest", "jest"])
def test_the_repositorys_own_test_runner_runs_the_moved_tests(tmp_path: Path, npm_cache, runner) -> None:
    wanted = {"vitest": "^2.1.0", "jest": "^29.7.0"}[runner]
    root_manifest = {"name": "shop", "private": True, "type": "module", "devDependencies": {runner: wanted}}
    broken = {"packages/shop-money/src/broken.test.ts": 'throw new Error("broken");\n'}
    check = js_standalone_check(_package(tmp_path / "good", PASSING, root_manifest=root_manifest), MONEY)
    assert check.status == "pass", check.evidence
    assert f"against the installed copy with {runner}." in check.evidence
    assert (check.facts["tests_run"], check.facts["tests_passed"]) == (1, 1)
    check = js_standalone_check(_package(tmp_path / "bad", {**PASSING, **broken}, root_manifest=root_manifest), MONEY)
    assert check.status == "fail"
    assert (check.facts["tests_run"], check.facts["tests_passed"]) == (2, 1)
    assert check.facts["failing_tests"] == ["packages/shop-money/src/broken.test.ts::loads"]


# A Python package never starts Node or npm.

def test_a_python_package_runs_the_python_step_and_never_the_npm_one(tmp_path: Path, monkeypatch, capsys) -> None:
    from test_package_apply import _repo as python_repo

    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("a Python package must never start Node or npm")

    called = []
    monkeypatch.setattr(codeseams.packaging.package_apply, "js_standalone_check", refuse)
    monkeypatch.setattr(codeseams.proving.proof_standalone_js, "find_node", refuse)
    monkeypatch.setattr(codeseams.proving.proof_standalone_js, "npm_command", refuse)
    monkeypatch.setattr(codeseams.packaging.package_apply, "standalone_check", lambda work, target, python, no_tests_ok: (
        called.append(target.import_name) or Check(STEP, "pass", "stub")))
    root = python_repo(tmp_path / "shop")
    code, out, err = _seams(root, monkeypatch, capsys, "apply", "--json", "--package", "src/shop/textkit")
    assert code is ExitCode.CLEAN, err
    assert _report(out)["status"] == "pass" and called == ["shop_textkit"]


def test_the_step_modules_have_docstrings_and_short_functions() -> None:
    for name in ("proof_standalone_js", "standalone_npm", "standalone_runners"):
        tree = ast.parse(source_file(name).read_text(encoding="utf-8"))
        assert ast.get_docstring(tree), name
        for node_ in ast.walk(tree):
            if isinstance(node_, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert node_.end_lineno - node_.lineno + 1 <= 40, f"{name}.{node_.name}"
