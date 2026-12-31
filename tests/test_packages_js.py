"""Test that seams packages finds JavaScript and TypeScript modules that could stand alone, and never needs Node for Python."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import NodeMissing, find_node
from codeseams.package_map.package_text import comment_use


@pytest.fixture
def node() -> str:
    """Return Node, or skip when this machine has none."""
    try:
        return find_node()
    except NodeMissing:
        pytest.skip("Node is not installed here.")


def _public(*names: str) -> str:
    """Write one exported TS function per name. Each holds 3 code lines, a JSDoc line and a comment."""
    return "".join(f"/** Return the value. */\nexport function {name}(value: number): number {{\n  // Plain.\n"
                   f"  return value;\n}}\n\n" for name in names)


def _plain(*names: str) -> str:
    """Write one plain JS function per name, 3 code lines each."""
    return "".join(f"function {name}(value) {{\n  return value;\n}}\n\n" for name in names)


def _filler(lines: int) -> str:
    """Write a private table that holds exactly *lines* code lines, between blank, comment and block comment lines."""
    rows = "".join("  1,\n\n  // row\n  /* more */\n" for _ in range(lines - 2))
    return f"const table = [\n{rows}];\n"


LONG_LINE = "Clean up text for display " + "and keep it readable " * 7

SHOP = {
    "package.json": '{"name": "shop", "dependencies": {"date-fns": "^3.0.0", "lodash": "^4.0.0"}}\n',
    "tsconfig.json": ('{\n  // Paths for the app.\n  "compilerOptions": {\n    "baseUrl": ".",\n'
                      '    "paths": { "@/*": ["src/*"], },\n  },\n}\n'),
    # 3 public names over 60 lines, named and default exports both counted. A candidate with 1 movable test.
    "src/money.ts": ("// Copyright 2026 Shop people. MIT License.\n/** Convert and format money amounts.\n *\n"
                     " * More words.\n */\nimport { randomUUID } from \"node:crypto\";\nimport { format } from \"date-fns\";"
                     "\n\nexport const CURRENCY = \"EUR\";\n\n" + _public("formatPrice", "parsePrice", "round")
                     + "export default class Money {}\n" + _filler(47)),
    # A directory module with an index file. Its own tests do not count as lines. Its long comment is cut to 120.
    "src/textkit/index.ts": f"// {LONG_LINE}\nexport * from \"./clean\";\n",
    "src/textkit/clean.ts": ('import path from "path";\nimport { flow } from "lodash/fp";\n\n'
                             + _public("slugify", "stripAccents") + _filler(50)),
    "src/textkit/__tests__/clean.test.ts": ('import { expect, it } from "vitest";\nimport { slugify } from "../clean";\n'
                                            + "it('slugs', () => expect(slugify(1)).toBe(1));\n" * 40),
    # CommonJS. Exactly 5 names over 50 lines is a candidate. No leading comment, so no description.
    "src/exact.js": ('"use strict";\n' + _plain("e1", "e2", "e3", "e4", "e5")
                     + "module.exports = { e1, e2, e3, e4, e5 };\n" + _filler(33)),
    # 6 names over 55 lines. Too thin, used most by cart.
    "src/thin.ts": "// Thin.\n" + _public("t1", "t2", "t3", "t4", "t5", "t6") + _filler(37),
    # 1 name over 49 lines is too small to list.
    "src/small.ts": "// Small.\n" + _public("tiny") + _filler(46),
    # No outside caller, so it is not listed.
    "src/unused.ts": "// Unused.\n" + _public("lonely") + _filler(60),
    # Imports another module of the repository inside a function, only as a type, or a file that is not code.
    "src/lazy.ts": ('// Lazy.\nexport async function total() {\n  const { CURRENCY } = await import("./money");\n'
                    "  return CURRENCY;\n}\n" + _filler(60)),
    "src/typed.ts": ('// Typed.\nimport type { Cart } from "@/cart";\nexport function make(): number {\n  return 1;\n}\n'
                     + _filler(60)),
    "src/styles.ts": '// Styles.\nimport "./theme.css";\nexport const theme = 1;\n' + _filler(60),
    "src/theme.css": "body { color: black; }\n",
    "src/cart.ts": ('// Cart.\nimport Money, { formatPrice } from "@/money";\nimport { t1, t2, t3, t4 } from "./thin";\n'
                    'import { tiny } from "./small";\nimport { total } from "./lazy";\nimport { theme } from "./styles";\n'
                    'import { slugify } from "./textkit";\nconst { e1, e2, e3 } = require("./exact");\n\n'
                    "export class Cart {}\n"),
    "src/orders.tsx": ('// Orders.\nimport * as money from "./money.js";\nimport * as thin from "@/thin";\n'
                       'import { make } from "./typed";\nimport { Cart } from "./cart";\nconst exact = require("./exact");\n\n'
                       "export function Orders() {\n  return <div>{money.CURRENCY}{thin.t5()}{thin.t6()}"
                       "{exact.e4}{exact.e5}{make()}</div>;\n}\n"),
    "src/index.ts": '// The shop.\nexport * from "./textkit";\nexport { Cart } from "./cart";\n',
    "src/broken.ts": "export function oops( {\n",
    # Movable: only the module, Node built-ins and packages.
    "src/money.test.ts": ('import { it } from "vitest";\nimport { formatPrice, round } from "./money";\n\n'
                          "it('formats', () => formatPrice(round(1)));\n"),
    # Not movable: it also imports a shared test helper.
    "tests/money-helpers.test.ts": 'import { parsePrice } from "../src/money";\nimport { make } from "./helpers";\n',
    "tests/helpers.ts": "export function make() {\n  return 1;\n}\n",
}


def _write(root: Path, files: dict[str, str]) -> None:
    """Write a small repository."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _packages(root: Path, monkeypatch, capsys, *extra: str) -> tuple[ExitCode, str, str]:
    """Run seams packages in *root* and return the exit code, stdout and stderr."""
    monkeypatch.chdir(root)
    code = run(["packages", *extra])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.fixture
def report(tmp_path: Path, node: str, monkeypatch, capsys) -> dict:
    """Write the TypeScript shop, run seams packages --format json and return the report."""
    _write(tmp_path, SHOP)
    code, out, _ = _packages(tmp_path, monkeypatch, capsys, "--format", "json")
    assert code is ExitCode.CLEAN
    return json.loads(out)


def _cards(report: dict) -> dict[str, dict]:
    """Return the candidate cards by name."""
    return {card["name"]: card for card in report["candidates"]}


def test_js_candidates_import_no_other_repository_module(report: dict) -> None:
    """Dynamic, type-only, aliased and non-code imports of repository files all keep a module off the list."""
    names = [card["name"] for card in report["candidates"]]

    assert names == ["src/money.ts", "src/textkit", "src/exact.js"]
    listed = names + [item["name"] for item in report["merge_suggestions"]]
    for module in ("src/cart.ts", "src/orders.tsx", "src/lazy.ts", "src/typed.ts", "src/styles.ts", "src",
                   "src/textkit/clean.ts"):
        assert module not in listed
    assert {card["language"] for card in report["candidates"]} == {"javascript"}


def test_js_cards_list_node_built_ins_apart_from_packages(report: dict) -> None:
    """`node:crypto` and `path` are built-ins. `lodash/fp` is the lodash package."""
    cards = _cards(report)

    assert cards["src/money.ts"]["dependencies"] == {"stdlib": ["crypto"], "third_party": ["date-fns"]}
    assert cards["src/textkit"]["dependencies"] == {"stdlib": ["path"], "third_party": ["lodash"]}
    assert cards["src/exact.js"]["dependencies"] == {"stdlib": [], "third_party": []}


def test_js_public_names_count_named_and_default_exports_that_outside_code_imports(report: dict) -> None:
    """Named, default, namespace members, aliases, require and `export *` all count. Tests do not count."""
    cards = _cards(report)

    assert cards["src/money.ts"]["public_names"] == ["CURRENCY", "default", "formatPrice"]
    assert cards["src/textkit"]["public_names"] == ["slugify", "stripAccents"]
    assert cards["src/exact.js"]["public_names"] == ["e1", "e2", "e3", "e4", "e5"]


def test_js_lines_leave_out_blanks_comments_and_tests(report: dict) -> None:
    """Lines count code only. A directory module sums its files without its own test files."""
    cards = _cards(report)

    assert cards["src/money.ts"]["lines"] == 60
    assert cards["src/textkit"]["lines"] == 59
    assert cards["src/exact.js"]["lines"] == 50


def test_js_thin_and_small_modules(report: dict) -> None:
    """A thin module is a merge suggestion with its biggest caller. Small and unused modules are not listed."""
    assert report["merge_suggestions"] == [
        {"name": "src/thin.ts", "lines": 55, "public_names": ["t1", "t2", "t3", "t4", "t5", "t6"],
         "merge_into": "src/cart.ts", "names_used": 4},
    ]
    listed = [item["name"] for item in report["candidates"] + report["merge_suggestions"]]
    assert "src/small.ts" not in listed and "src/unused.ts" not in listed


def test_js_cards_count_movable_tests(report: dict) -> None:
    """A movable test imports only the module, built-ins and packages. A module with none shows 0."""
    cards = _cards(report)

    assert cards["src/money.ts"]["tests"] == 1
    assert cards["src/money.ts"]["test_files"] == ["src/money.test.ts"]
    assert cards["src/textkit"]["test_files"] == ["src/textkit/__tests__/clean.test.ts"]
    assert cards["src/exact.js"]["tests"] == 0


def test_js_use_comes_from_the_leading_comment(report: dict) -> None:
    """The first comment line that is not a license, cut to 120 characters, else no description."""
    cards = _cards(report)

    assert cards["src/money.ts"]["use"] == "Convert and format money amounts."
    assert cards["src/exact.js"]["use"] == "no description"
    use = cards["src/textkit"]["use"]
    assert len(use) == 120 and use.endswith("...") and use.startswith("Clean up text for display")


def test_a_js_file_that_fails_to_parse_is_named_and_skipped(tmp_path: Path, node: str, monkeypatch, capsys) -> None:
    """The broken file is named on stderr and in the JSON skipped list, and the run exits 0."""
    _write(tmp_path, SHOP)
    code, out, err = _packages(tmp_path, monkeypatch, capsys, "--format", "json")

    assert code is ExitCode.CLEAN
    assert "Skipped src/broken.ts because it does not parse." in err
    assert json.loads(out)["skipped"] == ["src/broken.ts"]


def test_js_text_output_shows_cards_by_lines(tmp_path: Path, node: str, monkeypatch, capsys) -> None:
    """Terminal text shows each card with Node built-ins, largest first, then the merge suggestion."""
    _write(tmp_path, SHOP)
    code, out, _ = _packages(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    assert out.startswith("3 modules could stand alone as packages.\n")
    assert ("src/money.ts (60 lines)\n  Use: Convert and format money amounts.\n"
            "  Public names: CURRENCY, default, formatPrice\n  Node built-ins: crypto\n"
            "  Third-party: date-fns\n  Tests: 1 (src/money.test.ts)\n") in out
    assert out.index("src/money.ts (") < out.index("src/textkit (") < out.index("src/exact.js (")
    assert "  src/thin.ts has 55 lines and 6 public names. Merge it into src/cart.ts, which uses 4 of them." in out


def test_the_model_describes_a_js_module_with_no_comment(tmp_path: Path, node: str, monkeypatch, capsys) -> None:
    """Only the module with no leading comment asks the model, and the run reports the call."""
    script = "import json; print(json.dumps({'use': 'Pick the right e for a number.'}))"
    _write(tmp_path, _js_model(script))
    _, out, _ = _packages(tmp_path, monkeypatch, capsys, "--format", "json")
    report = json.loads(out)

    assert _cards(report)["src/exact.js"]["use"] == "Pick the right e for a number."
    assert report["usage"]["calls"] == 1
    assert report["unusable"] == []


def _js_model(script: str, timeout: float | None = None) -> dict[str, str]:
    """Return the JS shop with a command model that runs a short Python script."""
    argv = json.dumps([sys.executable, "-c", script])
    extra = f"timeout_seconds = {timeout}\n" if timeout else ""
    return {**SHOP, "pyproject.toml": f"[tool.seams.model]\nprovider = 'command'\nargv = {argv}\n{extra}"}


def test_a_js_use_answer_is_checked_retried_and_listed(tmp_path: Path, node: str, monkeypatch, capsys) -> None:
    """Bad JSON twice makes 2 calls, leaves no description and lists the module with its last error."""
    _write(tmp_path, _js_model("print('{not json')"))
    code, out, _ = _packages(tmp_path, monkeypatch, capsys, "--format", "json")
    report = json.loads(out)

    assert code is ExitCode.CLEAN
    assert _cards(report)["src/exact.js"]["use"] == "no description"
    assert report["usage"]["calls"] == 2
    assert report["unusable"] == [{"id": "src/exact.js", "error": "The answer is not a JSON object."}]


def test_a_js_use_timeout_stops_with_exit_2(tmp_path: Path, node: str, monkeypatch, capsys) -> None:
    """A timeout while describing a JS module is never a pass."""
    _write(tmp_path, _js_model("import time; time.sleep(5)", timeout=0.5))
    code, out, err = _packages(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.TOOL_ERROR
    assert out == ""
    assert "gave no answer to the request to describe src/exact.js, a timeout." in err
    assert "Model calls: 1." in err


def test_no_js_candidates_says_so_and_exits_0(tmp_path: Path, node: str, monkeypatch, capsys) -> None:
    """A JS repository where nothing could stand alone says so plainly."""
    _write(tmp_path, {"app.js": 'const { go } = require("./lib");\ngo();\n', "lib.js": "exports.go = () => 1;\n"})
    code, out, err = _packages(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    assert out.splitlines()[0] == "No module could stand alone as a package."
    assert err == ""


def test_python_and_typescript_candidates_are_listed_together(tmp_path: Path, node: str, monkeypatch, capsys) -> None:
    """A repository with both languages lists both, ordered by lines."""
    python = {"report.py": '"""Write reports."""\n' + "".join(f"X{i} = {i}\n" for i in range(70)),
              "main.py": "from report import X1\n"}
    _write(tmp_path, {**SHOP, **python})
    _, out, _ = _packages(tmp_path, monkeypatch, capsys, "--format", "json")
    cards = json.loads(out)["candidates"]

    assert [(card["name"], card["language"]) for card in cards] == [
        ("report.py", "python"), ("src/money.ts", "javascript"), ("src/textkit", "javascript"),
        ("src/exact.js", "javascript")]


def _fake_node(tmp_path: Path) -> tuple[Path, Path]:
    """Return a stand-in Node that leaves a mark when started, and the mark's path."""
    mark = tmp_path / "node-started"
    script = tmp_path / "fake-node"
    script.write_text(f"#!/bin/sh\ntouch '{mark}'\necho not json\n")
    script.chmod(0o755)
    return script, mark


@pytest.mark.skipif(os.name == "nt", reason="The stand-in Node is a shell script.")
def test_a_python_repository_never_starts_node(tmp_path: Path, monkeypatch, capsys) -> None:
    """seams packages on a Python project leaves Node alone."""
    _write(tmp_path / "project", {"app.py": "from lib import go\n", "lib.py": '"""Lib."""\ndef go():\n    pass\n'})
    node, mark = _fake_node(tmp_path)
    monkeypatch.setenv("SEAMS_NODE", str(node))
    code, _, _ = _packages(tmp_path / "project", monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    assert not mark.exists()


def test_without_node_js_files_are_left_out_with_one_warning(tmp_path: Path, monkeypatch, capsys) -> None:
    """With no Node the Python candidates still show and stderr says what was left out."""
    python = {"report.py": '"""Write reports."""\n' + "".join(f"X{i} = {i}\n" for i in range(70)),
              "main.py": "from report import X1\n", "web/page.js": "function show() {}\n"}
    _write(tmp_path, python)

    def missing() -> str:
        raise NodeMissing("Reading them needs Node 18 or newer.")

    monkeypatch.setattr("codeseams.js_files.js_helper.find_node", missing)
    code, out, err = _packages(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    assert "report.py (70 lines)" in out
    assert "Left out 1 JavaScript or TypeScript files." in err and "Node 18" in err


def test_comment_use_skips_license_and_tool_comments() -> None:
    """License blocks, `@ts-check` and `eslint-disable` lines say nothing about the module."""
    comments = ["/*\n * Copyright 2026.\n * Permission is granted.\n */", "// @ts-check", "/* eslint-disable */",
                "/**\n * Parse dates.\n * More.\n */"]
    assert comment_use(comments) == "Parse dates."
    assert comment_use(["// @ts-nocheck"]) is None
