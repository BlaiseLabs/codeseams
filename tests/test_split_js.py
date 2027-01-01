"""Test that seams split says what holds JavaScript and TypeScript code, and splits it with every member kept."""

from __future__ import annotations

import io
import json
import os
import subprocess
from pathlib import Path

import pytest
from test_apply import git_identity  # noqa: F401  (autouse)

from codeseams.cli import _split_arguments, run
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError, find_node, run_helper
from codeseams.split.js_report import js_analyse, used_in_part
from codeseams.split.pieces import _grouped
from codeseams.split_run.run import run_split

TS_MORPH = Path(__file__).parents[1] / "js" / "node_modules" / "ts-morph" / "dist" / "ts-morph.js"
FILLER = "\n".join(f"    // step {number}" for number in range(200))


@pytest.fixture(autouse=True)
def node(monkeypatch) -> str:
    """Put Node on the PATH, or skip when this machine has none."""
    try:
        found = find_node()
    except HelperError:
        pytest.skip("Node is not installed here.")
    monkeypatch.setenv("PATH", f"{Path(found).parent}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("SEAMS_TS_MORPH", str(TS_MORPH))
    return found


def _write(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "start"], cwd=root, check=True)
    return root


def _reasons(text: str, name: str, path: str = "src/queue.ts", tests: tuple[dict, ...] = ()) -> set[str]:
    facts = run_helper("split_facts", {"path": path, "text": text, "tests": list(tests)})
    return next(set(item["reasons"]) for item in facts["classes"][0]["methods"] if item["name"] == name)


def _split(text: str, methods: list[str], path: str = "src/queue.ts", **more: object) -> dict:
    suffix = Path(path).suffix
    part = {"file": f"src/queue-part{suffix}", "name": "QueuePart", "doc": "Holds a part.", "methods": methods}
    return run_helper("split_class", {"path": path, "text": text, "class": "Queue", "parts": [part],
                                      "shared": f"src/queue-shared{suffix}", **more})


def _checked(text: str, answer: dict, path: str = "src/queue.ts") -> list[str]:
    after = [{"path": name, "text": body} for name, body in answer["files"].items()]
    return run_helper("split_check", {"before": {"path": path, "text": text}, "after": after, "class": "Queue",
                                      "parts": ["QueuePart"]})["problems"]


@pytest.mark.parametrize(("method", "reason"), [
    ("private take() { return 1; }", "hidden"),
    ("take() { return this.#left; }", "hash_private"),
    ("get take() { return 1; }", "accessor"),
    ("take = () => 1;", "field_function"),
    ("take(): this { return this; }", "own_type"),
    ("take() { made += 1; }", "own_file"),
    ("take() { return import.meta.url; }", "own_file"),
])
def test_each_reason_a_method_stays_is_named(method: str, reason: str) -> None:
    text = f"let made = 0;\nexport class Queue {{\n  #left = 1;\n  {method}\n}}\n"
    assert reason in _reasons(text, "take")


def test_a_plain_method_is_free() -> None:
    assert _reasons("export class Queue {\n  items = [1];\n  take() { return this.items.pop(); }\n}\n", "take") == set()


def test_a_method_a_test_searches_for_as_text_stays() -> None:
    text = "export class Queue {\n  take() { return pick(1); }\n  add() { return 2; }\n}\n"
    test = {"path": "test/queue.test.ts", "text": (
        "import { readFileSync } from 'node:fs';\nconst src = readFileSync('src/queue.ts', 'utf8');\n"
        "test('x', () => { assert.match(src, /return pick\\(/); });\n")}
    assert "read_as_text" in _reasons(text, "take", tests=(test,))
    assert _reasons(text, "add", tests=(test,)) == set()


def test_typescript_methods_move_word_for_word_with_a_type_for_this() -> None:
    text = ("import { load } from './load';\n\nexport class Queue {\n  private items: string[] = [];\n\n"
            "  /** Take one. */\n  take(): string | undefined { return load(this.items); }\n\n  size() { return 1; }\n}\n")
    answer = _split(text, ["take"])
    helper, original = answer["files"]["src/queue-part.ts"], answer["files"]["src/queue.ts"]
    assert "/** Take one. */\n  take(this: Queue): string | undefined { return load(this.items); }" in helper
    assert "import { load } from './load';" in helper
    assert "load" not in original
    assert "class Queue extends QueuePart {" in original
    assert "\n  items: string[] = [];" in original
    assert _checked(text, answer) == []


def test_the_check_sees_a_method_whose_code_changed() -> None:
    text = "export class Queue {\n  take() { return 1; }\n  size() { return 1; }\n}\n"
    answer = _split(text, ["take"])
    answer["files"]["src/queue-part.ts"] = answer["files"]["src/queue-part.ts"].replace("return 1", "return 2")
    assert _checked(text, answer) == ["Queue.take changed"]


def test_public_methods_are_listed_when_code_uses_part_of_the_type(tmp_path: Path) -> None:
    text = "export class Queue {\n  take() { return 1; }\n  private left() { return 1; }\n}\n"
    root = _write(tmp_path / "p", {"src/queue.ts": text, "src/use.ts": (
        "import type { Queue } from './queue';\nexport type Small = Pick<Queue, 'take'>;\n")})
    assert used_in_part(root, "src/queue.ts")
    answer = _split(text, ["take", "left"], partial=True)
    assert "declare take: OmitThisParameter<QueuePart['take']>;" in answer["files"]["src/queue.ts"]
    assert "declare left" not in answer["files"]["src/queue.ts"]
    assert _checked(text, answer) == []


def test_a_file_loaded_with_require_shares_its_own_definitions(tmp_path: Path) -> None:
    text = ("'use strict';\nconst path = require('path');\nconst STEP = 2;\nfunction twice(n) { return n * STEP; }\n"
            "class Queue {\n  constructor() { this.at = 1; }\n  move(n) { this.at += twice(n); return this.at; }\n"
            "  name(p) { return path.basename(p); }\n  same() { return twice(this.at); }\n}\nmodule.exports = { Queue, twice };\n")
    answer = _split(text, ["move", "name"], path="src/queue.js")
    root = _write(tmp_path / "p", answer["files"])
    script = "const { Queue, twice } = require('./src/queue.js'); const q = new Queue(); console.log(q.move(2), q.name('a/b'), q.same(), twice(4))"
    for first in ("", "require('./src/queue-part.js');"):
        ran = subprocess.run(["node", "-e", first + script], cwd=root, capture_output=True, text=True, check=False)
        assert ran.stdout == "5 b 10 8\n", ran.stderr


def test_groups_that_use_each_other_are_pulled_apart() -> None:
    def piece(name: str, *uses: str) -> dict:
        return {"names": [name], "lines": 100, "uses": list(uses), "kind": "function", "doc": ""}

    pieces = [piece("a", "low"), piece("b"), piece("c", "b"), piece("low")]
    answer = {"modules": [{"module": "one", "names": ["a", "b"]}, {"module": "two", "names": ["c", "low"]}]}
    groups = _grouped(answer, pieces)
    home = {name: index for index, group in enumerate(groups) for name in group["names"]}
    assert len(groups) == 2
    assert all(home[used] <= home[item["names"][0]] for item in pieces for used in item["uses"])


def test_one_very_long_function_is_named_and_nothing_is_changed(tmp_path: Path) -> None:
    body = "\n".join(f"  console.log({number});" for number in range(400))
    root = _write(tmp_path / "p", {"src/app.ts": f"export function App() {{\n{body}\n}}\n", "src/app.test.ts": "import './app';\n"})
    report = js_analyse(root, "src/app.ts")
    assert report["verdict"] == "nothing_to_do"
    assert "App is one very long function" in report["say"]


def test_a_small_file_with_one_class_is_left_alone(tmp_path: Path) -> None:
    root = _write(tmp_path / "p", {"src/queue.ts": "export class Queue {\n" + "  // x\n" * 200 + "}\n"})
    assert js_analyse(root, "src/queue.ts")["verdict"] == "nothing_to_do"


def test_a_folder_without_git_still_gets_a_report(tmp_path: Path) -> None:
    """It used to stop with an internal error, because the list of test files came from git alone."""
    for name in ("src/queue.ts", "src/queue.test.ts", "node_modules/other/other.test.ts"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("export class Queue {\n" + "  // x\n" * 200 + "}\n", encoding="utf-8")
    assert js_analyse(tmp_path, "src/queue.ts")["tests_found"] == 1


def test_force_stands_alone_or_names_reasons() -> None:
    assert _split_arguments(["split", "a.ts", "--force"]) == ["split", "a.ts", "--force"]
    assert _split_arguments(["split", "a.ts", "--force=private"]) == ["split", "a.ts", "--force-only=private"]


CLASS = ("export class Queue {\n  items = [1, 2];\n  private left = 1;\n"
         f"  take() {{\n{FILLER}\n    return this.items.pop();\n  }}\n"
         f"  count() {{\n{FILLER}\n    return this.left;\n  }}\n}}\n")


class _Model:
    """A plan model that always groups the same two methods."""

    name, last_usage, schema_support, context_tokens = "fake", None, "none", 100_000

    def complete(self, messages: list, **_: object) -> str:
        parts = [{"name": "QueueTake", "module": "queue-take", "doc": "Takes.", "methods": ["take", "count"]}]
        return json.dumps({"parts": parts, "modules": []})


class _Groups:
    def has(self, _: str) -> bool:
        return True

    def model(self, _: str) -> _Model:
        return _Model()

    def lines(self) -> list[str]:
        return []

    def as_json(self) -> dict:
        return {}


def _split_run(root: Path, monkeypatch, command: str = "node -e 0", **options: object) -> tuple[ExitCode, str, str]:
    monkeypatch.chdir(root)
    out, err = io.StringIO(), io.StringIO()
    settings = {"proof": {"test_command": command}} if command else {}
    code = run_split(root, "src/queue.ts", options, settings, _Groups, out, err)
    return code, out.getvalue(), err.getvalue()


def test_force_alone_splits_on_a_new_branch_and_undo_takes_it_back(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _write(tmp_path / "p", {"src/queue.ts": CLASS, "src/queue.test.ts": "import './queue';\n"})
    code, out, err = _split_run(root, monkeypatch, force="all")
    assert code == ExitCode.CLEAN, err
    assert "tests unchanged  No test file" in out
    assert "class QueueTake" in (root / "src/queue-take.ts").read_text()
    assert run(["undo"]) == ExitCode.CLEAN
    assert (root / "src/queue.ts").read_text() == CLASS


def test_without_force_it_says_why_not_and_how_to_do_it_anyway(tmp_path: Path, monkeypatch) -> None:
    root = _write(tmp_path / "p", {"src/queue.ts": CLASS})
    code, out, _ = _split_run(root, monkeypatch)
    assert code == ExitCode.CLEAN
    assert "There are no tests" in out
    assert "seams split src/queue.ts --force splits it anyway" in out
    assert (root / "src/queue.ts").read_text() == CLASS


def test_force_with_no_test_command_says_nothing_proved_it(tmp_path: Path, monkeypatch) -> None:
    root = _write(tmp_path / "p", {"src/queue.ts": CLASS})
    code, out, err = _split_run(root, monkeypatch, command="", force="all")
    assert code == ExitCode.CLEAN, err
    assert "no test proved this" in out


def test_failing_tests_after_the_split_leave_the_branch_alone(tmp_path: Path, monkeypatch) -> None:
    root = _write(tmp_path / "p", {"src/queue.ts": CLASS, "src/queue.test.ts": "import './queue';\n"})
    look = "node -e \"process.exit(require('fs').readFileSync('src/queue.ts','utf8').includes('extends') ? 1 : 0)\""
    code, _, err = _split_run(root, monkeypatch, command=look, force="all")
    assert code != ExitCode.CLEAN
    assert "Nothing was changed on your branch" in err
    assert (root / "src/queue.ts").read_text() == CLASS
