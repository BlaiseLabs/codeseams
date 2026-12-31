"""Test the five proof checks seams apply runs for JavaScript and TypeScript moves, in repos with no pyproject.toml."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from test_proof import (  # noqa: F401  (clean_git is autouse and no_model_or_network is asked for by name)
    _apply,
    _assert_rolled_back,
    _branches,
    _edit,
    _git,
    _repo,
    _saved,
    _start,
    _status,
    clean_git,
    no_model_or_network,
)

import codeseams.applying.apply
import codeseams.proving.proof_imports
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError, find_node
from codeseams.moves.move_js import move_js
from codeseams.moves.move_python import Move
from codeseams.proving.proof import CHECKS, NO_OUTPUT_WARNING
from codeseams.proving.proof_js import compare_js_imports, compare_js_trees, js_after, js_snapshot

PACKAGE = '{"type": "module"}\n'
JS_APP = {
    "package.json": PACKAGE,
    "src/main.js": ("// Main jobs.\n\nexport function first() {\n  return 1; // the start\n}\n\n"
                    "export function second() {\n  return first() + 1;\n}\n"),
    "show.mjs": 'import { first, second } from "./src/main.js";\n\nconsole.log(first(), second());\n',
}
TS_APP = {
    "package.json": PACKAGE,
    "src/main.ts": ("// Main jobs.\n\nexport interface Step {\n  size: number;\n}\n\n"
                    "export function first(): Step {\n  return { size: 1 }; // the start\n}\n\n"
                    "export function second(): number {\n  return first().size + 1;\n}\n"),
}
SHOW = "node show.mjs"
AFTER_MOVES = "require('fs').existsSync('src/steps.js')"


@pytest.fixture(autouse=True)
def node(monkeypatch) -> str:
    """Put Node on the PATH for the proof commands, or skip when this machine has none."""
    try:
        found = find_node()
    except HelperError:
        pytest.skip("Node is not installed here.")
    monkeypatch.setenv("PATH", f"{Path(found).parent}{os.pathsep}{os.environ.get('PATH', '')}")
    return found


def _plan(suffix: str, first: tuple[str, ...]) -> str:
    """Return a plan that moves *first* out of src/main into a steps module and keeps second in main."""
    members = ", ".join(json.dumps(f"src/main{suffix}::{name}") for name in first)
    return (f'version = 1\nseed = 0\n\n[[module]]\nname = "steps"\npurpose = "Gives the first step."\n'
            f'members = [{members}]\n\n[[module]]\nname = "main"\npurpose = "Runs the jobs."\n'
            f'members = ["src/main{suffix}::second"]\n')


def _proof(test_command: str = "node -e 0", outputs: list[str] | None = None) -> str:
    """Return a seams.toml with a [proof] table."""
    lines = ["[proof]", f"test_command = {json.dumps(test_command)}"]
    if outputs is not None:
        lines.append(f"output_commands = {json.dumps(outputs)}")
    return "\n".join(lines) + "\n"


def _js_repo(root: Path, proof: str | None = None, files: dict[str, str] | None = None) -> Path:
    """Make a JavaScript repository with no pyproject.toml and a plan that moves first into src/steps.js."""
    made = _repo(root, _proof() if proof is None else proof, files or JS_APP, _plan(".js", ("first",)))
    assert not (made / "pyproject.toml").exists()
    return made


def _ts_repo(root: Path, proof: str | None = None) -> Path:
    """Make a TypeScript repository with no pyproject.toml and a plan that moves Step and first into src/steps.ts."""
    made = _repo(root, _proof() if proof is None else proof, TS_APP, _plan(".ts", ("Step", "first")))
    assert not (made / "pyproject.toml").exists()
    return made


def _after_move(monkeypatch, change) -> None:
    """Run *change* on the scratch worktree after each real JS move, to seed a failure the mover did not make."""
    real_move = codeseams.applying.apply.move_js

    def changed(work: Path, files: list[str], plan_move: Move, *rest: object) -> list[str]:
        touched = real_move(work, files, plan_move, *rest)
        change(work, plan_move)
        return touched

    monkeypatch.setattr(codeseams.applying.apply, "move_js", changed)


def _moved(work: Path, plan_move: Move) -> bool:
    """Say whether this move is the one that made the steps module."""
    return plan_move.module == "steps"


# Criterion 1. Tests exit 0 on the starting commit or apply refuses, and exit 0 again after the moves.

def test_js_tests_that_fail_on_the_starting_commit_refuse_the_start_and_branch_nothing(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """A JS repo's test command, read from seams.toml, must pass first. Exit 1, nothing branched or changed."""
    root = _js_repo(tmp_path, _proof('node -e "process.exit(3)"'))
    start = _start(root)

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert err[0].startswith("The tests fail on the starting commit, so the proof cannot start.")
    assert "exited 3" in err[0] and err[0].endswith("Apply refused, nothing was branched or changed.")
    assert _start(root) == start and not _branches(root, "seams/*")
    assert not any(line.startswith("Made branch") for line in out)


def test_js_tests_that_pass_before_and_fail_after_the_moves_fail_the_proof(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """A test command that passes only while src/steps.js is missing fails the tests check and rolls back."""
    command = f'node -e "process.exit({AFTER_MOVES} ? 1 : 0)"'
    root = _js_repo(tmp_path, _proof(command))
    start = _start(root)

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    saved = _assert_rolled_back(root, start, err, "tests")
    assert saved["checks"][0]["details"] == [command]
    assert any(line.split()[:2] == ["fail", "tests"] and "exited 0 before the moves and exited 1 after" in line
               for line in out)


# Criterion 2. Each moved definition has the same syntax tree, ignoring comments, whitespace and positions.

@pytest.mark.parametrize(("language", "old", "new"), [
    ("js", "return 1;", "return 2;"),
    ("ts", "return { size: 1 };", "return { size: 2 };"),
    ("ts", "first(): Step", "first(): Step | null"),
])
def test_a_one_token_change_to_a_moved_js_or_ts_function_fails_the_syntax_tree_step(
    tmp_path: Path, monkeypatch, capsys, language: str, old: str, new: str,
) -> None:
    """The tests still pass, so only the syntax tree check catches the change. In TS a type counts as a token."""
    root = (_js_repo if language == "js" else _ts_repo)(tmp_path)
    start = _start(root)
    target = f"src/steps.{language}"
    _after_move(monkeypatch, lambda work, plan_move: _moved(work, plan_move) and _edit(work / target, old, new))

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    saved = _assert_rolled_back(root, start, err, "syntax trees")
    assert [name for name, status in _status(saved).items() if status == "fail"] == ["syntax trees"]
    assert saved["checks"][1]["details"] == [(f"src/main.{language}::first and {target}::first have different "
                                              "syntax trees")]
    compared = 1 if language == "js" else 2
    assert any(f"1 of {compared} moved definitions changed" in line for line in out)


def _moved_tree(root: Path, body: str) -> list[str]:
    """Move `go` out of src/a.ts, give it a new body in src/b.ts and return the syntax tree problems."""
    files = {"src/a.ts": "export function go(value: number): number {\n  const step = 1;\n  return value + step;\n}\n\n"
                         "export function stay(): number {\n  return 0;\n}\n"}
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    _commit(root)
    moves = [Move("moved", "Holds go.", "src/b.ts", (("src/a.ts", ("go",)),))]
    before = js_snapshot(root, moves)
    move_js(root, sorted(files), moves[0])
    moved = root / "src/b.ts"
    original = "export function go(value: number): number {\n  const step = 1;\n  return value + step;\n}\n"
    _edit(moved, original, body)
    _commit(root)
    return compare_js_trees(moves, before, js_after(root, moves))[1]


def _commit(root: Path) -> None:
    """Commit every file in *root*, making it a repository first, so the proof can list the files git tracks."""
    first = [["init", "--quiet"]] if not (root / ".git").exists() else []
    for arguments in (*first, ["add", "--all"], ["commit", "--quiet", "-m", "x"]):
        subprocess.run(["git", *arguments], cwd=root, check=True, capture_output=True)


@pytest.mark.parametrize(("body", "same"), [
    (("/** Adds one. */\nexport function go(value: number): number {\n  const step = 1; // one\n"
      "  return value + step;\n}\n"), True),
    ("export function go(\n  value: number,\n): number {\n\n    const step = 1\n    return value +\n      step\n}\n", True),
    ("export function go(value: number): number {\n  let step = 1;\n  return value + step;\n}\n", False),
    ("export function go(value: number): number {\n  const step = 1;\n  return value * step;\n}\n", False),
    ("export function go(value: number): string {\n  const step = 1;\n  return value + step;\n}\n", False),
    ("export function go(value: number): number {\n  const step = 1;\n  return step + value;\n}\n", False),
    ("export function go(value: number): number {\n  const step = '1';\n  return value + step;\n}\n", False),
])
def test_js_syntax_trees_ignore_comments_and_spacing_but_not_one_token(tmp_path: Path, body: str, same: bool) -> None:
    """Comments, JSDoc, line breaks, semicolons and indentation do not count. let for const, an operator, a type,
    the order of operands and a string for a number each do."""
    problems = _moved_tree(tmp_path, body)

    assert problems == ([] if same else ["src/a.ts::go and src/b.ts::go have different syntax trees"])


def test_a_moved_js_definition_with_no_match_after_the_move_fails(tmp_path: Path) -> None:
    """A definition that is not in its new file after the move fails the step and names both places."""
    problems = _moved_tree(tmp_path, "export function went(value: number): number {\n  return value;\n}\n")

    assert problems == ["src/a.ts::go has no match at src/b.ts::go after the move"]


# Criterion 3. Every name importable from its old path leads to the same definition from the old and new paths.

def test_the_js_names_checked_are_every_export_types_included_and_not_private_ones(tmp_path: Path) -> None:
    """Exported values, interfaces and type aliases are checked by export name. A name the file does not export
    cannot be imported, so it is not checked."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.ts").write_text(
        "export interface Item {\n  size: number;\n}\n\nexport type Cents = number;\n\n"
        "function helper(): number {\n  return 1;\n}\n\nexport function go(item: Item): Cents {\n"
        "  return item.size + helper();\n}\n\nexport const LIMIT = 3;\n", encoding="utf-8")
    _commit(tmp_path)
    moves = [Move("moved", "Holds go.", "src/b.ts", (("src/a.ts", ("Item", "go")),))]

    before = js_snapshot(tmp_path, moves)
    move_js(tmp_path, ["src/a.ts"], moves[0])
    _commit(tmp_path)

    assert sorted(before.names) == [("src/a.ts", "Cents", ""), ("src/a.ts", "Item", "src/b.ts"),
                                    ("src/a.ts", "LIMIT", ""), ("src/a.ts", "go", "src/b.ts")]
    assert compare_js_imports(before, js_after(tmp_path, moves)) == []


@pytest.mark.parametrize(("language", "seed", "detail"), [
    ("js", ('export { first } from "./steps.js";\n', "export function first() {\n  return 1;\n}\n"),
     "first from src/main.js leads to src/main.js::first, not src/steps.js::first"),
    ("js", ('export { first } from "./steps.js";\n', ""), "src/main.js no longer exports first"),
    ("ts", ("Step", "Other"), "src/main.ts no longer exports Step"),
])
def test_an_old_js_or_ts_import_that_breaks_fails_the_old_imports_step(
    tmp_path: Path, monkeypatch, capsys, language: str, seed: tuple[str, str], detail: str,
) -> None:
    """A copy left at the old path leads to another definition, and a lost re-export, of a value or of a type,
    leaves the old path without the name. Either fails the step, rolls back and names the name."""
    root = (_js_repo if language == "js" else _ts_repo)(tmp_path)
    start = _start(root)
    old = f"src/main.{language}"

    def change(work: Path, plan_move: Move) -> None:
        if not _moved(work, plan_move):
            return
        text = (work / old).read_text(encoding="utf-8")
        line = next(item for item in text.splitlines(keepends=True) if item.startswith("export") and
                    seed[0] in item and " from " in item)
        _edit(work / old, line, line.replace(seed[0], seed[1]) if language == "ts" else seed[1])

    _after_move(monkeypatch, change)

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    saved = _assert_rolled_back(root, start, err, "old imports")
    assert detail in saved["checks"][2]["details"]


def test_js_old_imports_pass_through_the_re_export_for_values_and_types(tmp_path: Path, monkeypatch, capsys) -> None:
    """After a TS move the old path still leads to Step and first, and so does the new path."""
    root = _ts_repo(tmp_path)

    code, out, _ = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, out
    evidence = _saved(root)["checks"][2]["evidence"]
    assert evidence.startswith("3 names still import from the old path. The old and new paths give the same object "
                               "for 2 moved names.")
    assert 'export { type Step, first } from "./steps";' in (root / "src/main.ts").read_text(encoding="utf-8")


# Criterion 4. Cycles after the move are a subset of those before, and a new one is named by its files.

def test_a_new_js_import_cycle_after_the_move_fails_the_cycles_step(tmp_path: Path, monkeypatch, capsys) -> None:
    """src/steps.js importing src/main.js when it loads makes a new loop, which names both files."""
    root = _js_repo(tmp_path)
    start = _start(root)
    _after_move(monkeypatch, lambda work, plan_move: _moved(work, plan_move) and _edit(
        work / "src/steps.js", "// Gives the first step.\n",
        '// Gives the first step.\n\nimport { second } from "./main.js";\n\nexport const later = second;\n'))

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    saved = _assert_rolled_back(root, start, err, "cycles")
    assert saved["checks"][3]["details"] == [["src/main.js", "src/steps.js"]]
    assert any("src/main.js -> src/steps.js -> src/main.js" in line for line in out)


def test_an_old_js_cycle_that_stays_passes(tmp_path: Path, monkeypatch, capsys) -> None:
    """src/main.js and src/other.js load each other before the move and still do after it. Nothing new, so pass."""
    files = {**JS_APP, "src/main.js": 'import { third } from "./other.js";\n\n' + JS_APP["src/main.js"],
             "src/other.js": 'import { second } from "./main.js";\n\nexport function third() {\n'
                             "  return second() + 1;\n}\n"}
    plan = _plan(".js", ("first",)) + ('\n[[module]]\nname = "other"\npurpose = "Gives the third step."\n'
                                       'members = ["src/other.js::third"]\n')
    root = _repo(tmp_path, _proof(), files, plan)

    code, out, _ = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, out
    check = _saved(root)["checks"][3]
    assert check["status"] == "pass" and check["evidence"] == "1 import cycle before and 1 after, none new."


# Criterion 5. Output commands match stdout and exit code byte for byte. None set means skipped and a warning.

def test_matching_js_output_commands_pass(tmp_path: Path, monkeypatch, capsys) -> None:
    """node show.mjs prints the same before and after. Stderr with a timestamp is not compared."""
    noisy = 'node -e "console.error(Date.now()); console.log(42)"'
    root = _js_repo(tmp_path, _proof(outputs=[SHOW, noisy]))

    code, out, _ = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, out
    assert _status(_saved(root))["output commands"] == "pass"
    assert NO_OUTPUT_WARNING not in out


def test_changed_js_stdout_fails_and_names_the_first_differing_byte(tmp_path: Path, monkeypatch, capsys) -> None:
    """second() giving 3 instead of 2 after the move fails the step with the byte offset as evidence."""
    root = _js_repo(tmp_path, _proof(outputs=[SHOW]))
    start = _start(root)
    _after_move(monkeypatch, lambda work, plan_move: _moved(work, plan_move) and _edit(
        work / "src/main.js", "return first() + 1", "return first() + 2"))

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    saved = _assert_rolled_back(root, start, err, "output commands")
    assert saved["checks"][4]["details"] == [(f"{SHOW} gave stdout differs at byte 2, b'2\\n' before and "
                                              "b'3\\n' after")]


def test_a_changed_js_exit_code_fails_the_output_step(tmp_path: Path, monkeypatch, capsys) -> None:
    """The same stdout with another exit code is a failure."""
    command = f'node -e "console.log(1); process.exit({AFTER_MOVES} ? 1 : 0)"'
    root = _js_repo(tmp_path, _proof(outputs=[command]))
    start = _start(root)

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    saved = _assert_rolled_back(root, start, err, "output commands")
    assert saved["checks"][4]["details"] == [f"{command} gave exit code 0 before and 1 after"]


def test_with_no_js_output_commands_the_step_is_skipped_and_apply_goes_ahead(tmp_path: Path, monkeypatch,
                                                                            capsys) -> None:
    """Skipped, never a silent pass, with one warning line, and apply still exits 0."""
    root = _js_repo(tmp_path)

    code, out, _ = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    assert out.count(NO_OUTPUT_WARNING) == 1
    assert _status(_saved(root))["output commands"] == "skipped"


# Criterion 6. One line per check with status and evidence, saved as JSON. Any fail rolls back. No model call.

def test_the_js_proof_prints_one_line_per_check_saves_the_json_and_calls_no_model(
    tmp_path: Path, monkeypatch, capsys, no_model_or_network,  # noqa: F811
) -> None:
    """Five lines in a fixed order, the same in .seams/proof.json, no model and no Python import probe."""
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("a JavaScript proof must not start the Python import probe")

    monkeypatch.setattr(codeseams.proving.proof_imports, "probe", refuse)
    root = _js_repo(tmp_path, _proof(SHOW, outputs=[SHOW]))

    code, out, _ = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, out
    begin = out.index("Proof, with no model call.")
    rows = out[begin + 1:begin + 6]
    assert [row.split(None, 1)[1].startswith(check) for row, check in zip(rows, CHECKS)] == [True] * 5
    assert all(row.split()[0] == "pass" for row in rows)
    saved = _saved(root)
    assert [item["check"] for item in saved["checks"]] == list(CHECKS)
    assert all(set(item) == {"check", "status", "evidence", "details"} and item["evidence"]
               for item in saved["checks"])
    assert saved["passed"] is True and saved["model_calls"] == 0 and saved["rolled_back"] is False
    assert _saved(root)["checks"][1]["evidence"] == "1 moved definition compared, every syntax tree is the same."
