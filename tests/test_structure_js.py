"""Test model-free structure facts for JavaScript and TypeScript, read through the Node helper."""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from codeseams.js_files.js_helper import HelperError, find_node, run_helper
from codeseams.model_rules.settings import load_settings
from codeseams.package_map.purpose import comments_have_purpose, docstring_has_purpose, is_one_sentence
from codeseams.scoring.structure import cognitive_complexity, collect_facts

FIXTURES = Path(__file__).parent / "fixtures" / "structure_js"
ROOT = Path(__file__).parents[1]


def _node_or_skip() -> str:
    """Return Node, or skip when this machine has none."""
    try:
        return find_node()
    except HelperError:
        pytest.skip("Node is not installed here.")


def _scores(name: str) -> dict[str, int]:
    """Return every function's complexity in one fixture file, read by the helper."""
    _node_or_skip()
    text = (FIXTURES / name).read_text(encoding="utf-8")
    answer = run_helper("structure", {"files": [{"path": name, "text": text}]})
    return {item["name"]: item["complexity"] for item in answer["files"][0]["functions"]}


def _helper_file(name: str, text: str) -> dict[str, object]:
    """Return the helper's answer for one file."""
    _node_or_skip()
    return run_helper("structure", {"files": [{"path": name, "text": text}]})["files"][0]


@pytest.mark.parametrize("name", ["whitepaper.js", "whitepaper.ts"])
def test_whitepaper_examples_get_the_whitepaper_scores(name: str) -> None:
    """The SonarSource whitepaper's worked examples score 7, 1, 9 and 2 in JS and in TS."""
    assert _scores(name) == {"sumOfPrimes": 7, "getWords": 1, "myMethod": 9, "myMethod2": 2}


def test_whitepaper_examples_score_the_same_in_python() -> None:
    """The examples Python can express get the same scores from the Python reader."""
    tree = ast.parse((FIXTURES / "whitepaper.py").read_text(encoding="utf-8"))
    scores = {node.name: cognitive_complexity(node) for node in tree.body if isinstance(node, ast.FunctionDef)}

    assert scores == {"get_words": 1, "my_method": 9}


def test_constructs_that_differ_between_languages_get_their_stated_scores() -> None:
    """Ternaries, ??, ?., switch, else if, catch, recursion, callbacks and JSX each have a fixed score."""
    assert _scores("constructs.tsx") == {
        "ternary": 1,
        "nestedTernary": 3,
        "nullish": 1,
        "mixed": 2,
        "optionalChain": 0,
        "switchInLoop": 3,
        "elseIfElse": 3,
        "tryCatchFinally": 3,
        "factorial": 2,
        "eachTruthy": 2,
        "Banner": 1,
    }


def test_function_labels_cover_methods_objects_exports_and_callbacks() -> None:
    """Named functions are listed with their class or object, and nested functions count toward the outer one."""
    names = list(_scores("names.js"))

    assert names == [
        "default",
        "Parser.constructor",
        "Parser.read",
        "Parser.size",
        "Parser.onClick",
        "api.get",
        "api.put",
        "arrow",
        "outer",
        "module.exports.helper",
        "(anonymous at line 44)",
    ]


def test_a_file_that_does_not_parse_comes_back_as_an_error() -> None:
    """A syntax error leaves the file out instead of stopping the run."""
    assert "error" in _helper_file("broken.ts", "let x: = ;\n")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/** Reads config files. */\nexport const a = 1;\n", True),
        ("// Reads config files.\nexport const a = 1;\n", True),
        ("/**\n * Reads config files.\n * Then checks every key.\n */\nexport const a = 1;\n", True),
        ("#!/usr/bin/env node\n/*\n * Copyright 2026 Someone.\n * MIT License.\n */\n\n// Runs the tool.\nrun();\n", True),
        ("// SPDX-License-Identifier: MIT\n// Copyright 2026 Someone.\n\n/* Parses arguments. */\nrun();\n", True),
        ("/*\n * Copyright 2026 Someone.\n * Licensed under the MIT License.\n */\nrun();\n", False),
        ("// Reads files. Then writes them.\nrun();\n", False),
        ("/** */\nrun();\n", False),
        ("// Reads the config\n// files.\nrun();\n", False),
        ("run();\n// Runs the tool.\n", False),
        ("export const a = 1;\n", False),
    ],
)
def test_js_purpose_needs_a_leading_comment_whose_first_line_is_one_sentence(text: str, expected: bool) -> None:
    """Licence comments and the shebang are skipped, and the first line must be exactly one sentence."""
    item = _helper_file("module.js", text)

    assert comments_have_purpose(item["comments"]) is expected


def test_one_sentence_rule_is_shared_with_python_docstrings() -> None:
    """The same sentence rule decides Python docstrings and JS comments."""
    assert is_one_sentence("Read `pyproject.toml` settings.")
    assert not is_one_sentence("Reads files. Writes them.")
    assert not is_one_sentence("Reads the config")
    assert not is_one_sentence("...")
    assert docstring_has_purpose("\n    Collect facts.\n\n    More text. And more.\n")
    assert not docstring_has_purpose("")
    assert not docstring_has_purpose(None)


def _write(root: Path, files: dict[str, str]) -> None:
    """Write a small project."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _body(lines: int) -> str:
    """Return a file with a purpose comment and exactly *lines* physical lines."""
    return "// Holds values.\n" + "".join(f"export const v{index} = {index};\n" for index in range(lines - 1))


def test_js_facts_use_physical_lines_limits_and_the_same_fields_as_python(tmp_path: Path) -> None:
    """Lines count blanks and comments, limits are strict, and JS and Python share one report."""
    _node_or_skip()
    nested = "if (a) { if (b) { if (c) { if (d) { if (e) { return 1; } } } } }"  # 1 + 2 + 3 + 4 + 5 = 15
    _write(
        tmp_path,
        {
            "at_limit.ts": _body(10),
            "over_limit.mjs": _body(11),
            "budget.js": f"// Checks flags.\nexport function atBudget(a, b, c, d, e) {{ {nested} }}\n"
            f"export function overBudget(a, b, c, d, e, f) {{ {nested} if (f) {{ return 2; }} }}\n",
            "no_purpose.jsx": "\n// not first\nexport const view = () => <div />;\n",
            "comments_only.cjs": "// Nothing here yet\n",
            "tool.py": '"""Runs the tool."""\nvalue = 1\n',
            "seams.toml": "max_file_lines = 10\n",
        },
    )

    facts = collect_facts(tmp_path, load_settings(tmp_path))

    assert facts["source_files"] == 6
    assert facts["source_lines"] == 10 + 11 + 3 + 3 + 1 + 2
    assert facts["largest_file"] == {"path": "over_limit.mjs", "lines": 11, "share_pct": 36.7}
    assert facts["files_over_line_limit"] == [{"path": "over_limit.mjs", "lines": 11}]
    over = facts["functions_over_complexity"]
    assert [(item["function"], item["complexity"]) for item in over] == [("budget.js:overBudget", 16)]
    assert facts["files_without_purpose"] == ["no_purpose.jsx"]


def test_scan_leaves_out_tests_minified_vendored_and_git_ignored_js(tmp_path: Path) -> None:
    """Only the listed extensions are read, and tests come back with include_tests."""
    _node_or_skip()
    long_line = "export const data = [" + "1, " * 200 + "];\n"
    _write(
        tmp_path,
        {
            "src/app.ts": "// Starts the app.\nexport const a = 1;\n",
            "src/view.tsx": "// Shows the app.\nexport const b = 1;\n",
            "src/app.test.ts": "x();\n",
            "src/app.spec.js": "x();\n",
            "src/__tests__/app.js": "x();\n",
            "src/lib.min.js": "x();\n",
            "src/packed.js": long_line,
            "src/notes.md": "text\n",
            "node_modules/pkg/index.js": "x();\n",
            "src/generated.js": "x();\n",
            "src/untracked.js": "// Not committed yet.\nx();\n",
            ".gitignore": "src/generated.js\n",
        },
    )
    if shutil.which("git"):
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    else:
        (tmp_path / "src/generated.js").unlink()

    scanned = collect_facts(tmp_path, load_settings(tmp_path))
    (tmp_path / "seams.toml").write_text("include_tests = true\n")
    with_tests = collect_facts(tmp_path, load_settings(tmp_path))

    assert scanned["source_files"] == 3
    assert with_tests["source_files"] == 6
    assert with_tests["files_without_purpose"] == ["src/__tests__/app.js", "src/app.spec.js", "src/app.test.ts"]


def _seams(cwd: Path, env: dict[str, str], *extra: str) -> subprocess.CompletedProcess[str]:
    """Run `seams score --facts` in a folder with the given environment."""
    return subprocess.run(
        [sys.executable, "-m", "codeseams", "score", "--facts", *extra],
        cwd=cwd,
        env=env,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )


def _fake_node(tmp_path: Path) -> tuple[Path, Path]:
    """Return a stand-in Node that leaves a mark when started, and the mark's path."""
    mark = tmp_path / "node-started"
    script = tmp_path / "fake-node"
    script.write_text(f"#!/bin/sh\ntouch '{mark}'\necho not json\n")
    script.chmod(0o755)
    return script, mark


@pytest.mark.skipif(os.name == "nt", reason="The stand-in Node is a shell script.")
def test_python_projects_never_start_node(tmp_path: Path) -> None:
    """A Python-only project scans without Node. The same stand-in starts as soon as a JS file appears."""
    project = tmp_path / "project"
    _write(project, {"app.py": '"""Runs the app."""\nvalue = 1\n'})
    node, mark = _fake_node(tmp_path)
    env = {**os.environ, "SEAMS_NODE": str(node), "PYTHONPATH": str(ROOT / "src")}

    python_only = _seams(project, env)
    assert python_only.returncode == 0, python_only.stderr
    assert not mark.exists()

    _write(project, {"web.js": "// Runs the page.\nrun();\n"})
    with_js = _seams(project, env)
    assert mark.exists()
    assert with_js.returncode == 2
    assert "JavaScript helper failed" in with_js.stderr


def test_without_node_js_files_are_left_out_with_one_warning(tmp_path: Path, monkeypatch) -> None:
    """With no Node, a Python project with a stray script still gets its facts, and the run says what it left out."""
    project = tmp_path / "project"
    _write(project, {"app.py": '"""Runs the app."""\nvalue = 1\n', "static/web.js": "// Runs the page.\nrun();\n"})
    env = {key: value for key, value in os.environ.items() if key != "SEAMS_NODE"}
    env.update({"PATH": str(tmp_path / "empty"), "HOME": str(tmp_path), "PYTHONPATH": str(ROOT / "src")})

    completed = _seams(project, env)

    assert completed.returncode == 0, completed.stderr
    assert "Source: 2 lines in 1 files" in completed.stdout
    assert completed.stderr.count("Left out 1 JavaScript or TypeScript files.") == 1
    assert "needs Node 18 or newer" in completed.stderr
    for key in ("PATH", "HOME"):
        monkeypatch.setenv(key, env[key])
    monkeypatch.delenv("SEAMS_NODE", raising=False)
    with pytest.raises(HelperError, match="needs Node"):
        collect_facts(project, load_settings(project))


def test_facts_for_a_mixed_project_are_identical_across_runs_in_terminal_and_json(tmp_path: Path) -> None:
    """The four facts show in the terminal and under named JSON fields, the same on every run."""
    node = _node_or_skip()
    shutil.copytree(FIXTURES, tmp_path / "project")
    project = tmp_path / "project"
    _write(project, {"seams.toml": "max_file_lines = 60\nmax_complexity = 2\n", "bare.ts": "export const a = 1;\n"})
    env = {**os.environ, "SEAMS_NODE": node, "PYTHONPATH": str(ROOT / "src")}
    first, second = (_seams(project, env, "--json") for _ in "ab")
    terminal = _seams(project, env)

    assert first.returncode == 0, first.stderr
    assert first.stdout == second.stdout
    facts = json.loads(first.stdout)
    assert facts["largest_file"]["path"] == "constructs.tsx"
    assert facts["files_over_line_limit"] == [{"path": "constructs.tsx", "lines": facts["largest_file"]["lines"]}]
    assert {item["function"] for item in facts["functions_over_complexity"]} == {
        "constructs.tsx:nestedTernary", "constructs.tsx:switchInLoop", "constructs.tsx:elseIfElse",
        "constructs.tsx:tryCatchFinally", "whitepaper.js:sumOfPrimes", "whitepaper.js:myMethod",
        "whitepaper.ts:sumOfPrimes", "whitepaper.ts:myMethod", "whitepaper.py:my_method",
    }
    assert facts["files_without_purpose"] == ["bare.ts"]
    assert terminal.returncode == 0
    for expected in ("Largest file: constructs.tsx", "whitepaper.ts:sumOfPrimes", "bare.ts"):
        assert expected in terminal.stdout


def test_seams_own_js_helper_stays_within_the_default_limits() -> None:
    """The helper's own source passes the facts it reports."""
    node = _node_or_skip()
    env = {**os.environ, "SEAMS_NODE": node, "PYTHONPATH": str(ROOT / "src")}
    completed = _seams(ROOT / "js", env, "--json")

    assert completed.returncode == 0, completed.stderr
    facts = json.loads(completed.stdout)
    assert facts["source_files"] == 18  # helper, folder moves, structure, complexity, score, plan, proof, packages, package, resolve, movers, splitters
    assert facts["functions_over_complexity"] == []
    assert facts["functions_over_line_limit"] == []
    assert facts["files_without_purpose"] == []
