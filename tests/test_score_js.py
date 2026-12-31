"""Test the guessing score on JavaScript and TypeScript projects, with stub models and the Node helper."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from codeseams import cli
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError, NodeMissing, find_node
from codeseams.scoring.score import (
    PLAN_SOURCE_LIMIT,
    ScoreError,
    _leaks_name,
    _pick_files,
    guess_prompt,
    plan_prompt,
    ranked_files,
    score_project,
    source_files,
    write_questions,
)

PROJECT = {
    "src/cart.ts": (
        "// Copyright 2026 Example. MIT licence.\n\n"
        "/** Keep the items a shopper picked and their total. */\n"
        "import { round } from './money';\n\n"
        "export interface Shape { width: number }\n"
        "type Pence = number;\n"
        "enum Colour { Red, Blue }\n\n"
        "/** Hold the picked items. */\n"
        "export class Basket {\n"
        "  private items: Pence[] = [];\n\n"
        "  /** Put one more item in. */\n"
        "  add(price: Pence): void {\n"
        "    this.items.push(price);\n"
        "  }\n\n"
        "  total(): Pence {\n"
        "    return round(this.items.reduce((sum, item) => sum + item, 0));\n"
        "  }\n"
        "}\n"
    ),
    "src/money.ts": "/** Round amounts of money. */\nexport function round(value: number): number {\n  return Math.round(value);\n}\n",
    "src/user.service.ts": (
        "// Load and save shoppers.\n"
        "export async function loadShopper(id: string) {\n  return fetch(`/api/${id}`);\n}\n"
        "export const { primaryRegion, backupRegions: [firstBackup] } = readRegions();\n"
        "function readRegions() {\n  return { primaryRegion: 'eu', backupRegions: ['us'] };\n}\n"
    ),
    "lib/format.js": (
        "// Turn numbers into labels.\n"
        "exports.priceLabel = (value) => `£${value}`;\n"
        "module.exports.weightLabel = function (grams) {\n  return `${grams} g`;\n};\n"
        "var spacer = ' ';\n"
    ),
    "web/Checkout.tsx": (
        "// Show the checkout page.\n"
        "export default function Checkout({ total }: { total: number }) {\n"
        "  return <p>{total}</p>;\n}\n"
    ),
    "tools/seed.mjs": "#!/usr/bin/env node\n// Fill the shop with sample data.\nlet sampleCount = 3;\nconsole.log(sampleCount);\n",
    "config.cjs": "// Read the shop settings.\nconst shopName = 'demo';\nmodule.exports = { shopName };\n",
    # None of these are scanned: installed, built, minified or ignored by Git.
    "node_modules/leftpad/index.js": "module.exports = function leftpad() {};\n",
    "dist/bundle.js": "function bundled() {}\n",
    "web/vendor.min.js": "function minified() {}\n",
    "coverage/report.js": "function covered() {}\n",
    ".gitignore": "coverage/\n",
}
SCANNED = ["config.cjs", "lib/format.js", "src/cart.ts", "src/money.ts", "src/user.service.ts", "tools/seed.mjs",
           "web/Checkout.tsx"]


def _node_or_skip() -> str:
    """Return Node, or skip when this machine has none."""
    try:
        return find_node()
    except HelperError:
        pytest.skip("Node is not installed here.")


def _write(root: Path, files: dict[str, str]) -> None:
    """Write a small project, as a Git work tree so its ignore file applies."""
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=False, capture_output=True)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A JS and TS shop with one file of each kind, plus files the scan must leave out."""
    _node_or_skip()
    root = tmp_path / "shop"
    _write(root, PROJECT)
    return root


class Stub:
    """Write questions on the listed definitions, and open files in a fixed order that depends on the question."""

    name = "stub"

    def __init__(self, per_file: int | None = None, leak: str | None = None) -> None:
        self.per_file, self.leak, self.prompts = per_file, leak, []

    def complete(self, messages: list[dict[str, str]], **_: object) -> str:
        prompt = messages[-1]["content"]
        self.prompts.append(prompt)
        if prompt.startswith("Write "):
            return self._plan(prompt)
        if prompt.startswith("Rewrite "):
            return json.dumps({"question": "How does the plain case behave?"})
        return self._guess(prompt)

    def _plan(self, prompt: str) -> str:
        count = int(prompt.split()[1])
        count = count if self.per_file is None else min(count, self.per_file)
        names = json.loads(prompt.partition("\nDEFINITIONS\n")[2].partition("\nSOURCE\n")[0])
        questions = []
        for index in range(count):
            name = names[index % len(names)]
            token = hashlib.sha256(f"{name}/{index}/{prompt[-40:]}".encode()).hexdigest()[:8]
            text = f"How does {self.leak} case {token} behave?" if self.leak else f"How does case {token} behave?"
            questions.append({"question": text, "definition": name})
        return json.dumps({"questions": questions})

    @staticmethod
    def _guess(prompt: str) -> str:
        numbers = [int(line.partition(" ")[0]) for line in prompt.partition("\nFILES\n")[2]
                   .partition("\nQUESTION\n")[0].splitlines()]
        question = prompt.rpartition("\nQUESTION\n")[2]
        start = int(hashlib.sha256(question.encode()).hexdigest(), 16) % len(numbers)
        return json.dumps({"files": (numbers[start:] + numbers[:start])[:3]})


def test_the_scan_reads_js_and_ts_files_and_leaves_out_installed_built_minified_and_ignored_ones(project: Path) -> None:
    """Every JS and TS kind is scanned, with lines counted the same way as Python. Nothing else is."""
    files = source_files(project)

    assert [file.path for file in files] == SCANNED
    for file in files:
        assert file.lines == (project / file.path).read_text().count("\n")


def test_defined_names_cover_functions_classes_types_and_top_level_variables(project: Path) -> None:
    """The helper lists each top-level definition, destructured and CommonJS names included, and no inner ones."""
    names = {file.path: file.definitions for file in source_files(project)}

    assert names["src/cart.ts"] == ("Shape", "Pence", "Colour", "Basket")
    assert names["src/user.service.ts"] == ("loadShopper", "primaryRegion", "firstBackup", "readRegions")
    assert names["lib/format.js"] == ("priceLabel", "weightLabel", "spacer")
    assert names["web/Checkout.tsx"] == ("Checkout",)
    assert names["tools/seed.mjs"] == ("sampleCount",)
    assert names["config.cjs"] == ("shopName",)


def test_purpose_lines_come_from_the_first_comment_that_is_not_a_licence(project: Path) -> None:
    """The guesser sees each file's purpose comment, never a licence line or code."""
    purposes = {file.path: file.purpose for file in source_files(project)}

    assert purposes["src/cart.ts"] == "Keep the items a shopper picked and their total."
    assert purposes["tools/seed.mjs"] == "Fill the shop with sample data."
    prompt = guess_prompt({"question": "Where is the total kept?"}, source_files(project))
    assert '{"files":[3,1]}' in prompt and "a.py" not in prompt and "Copyright" not in prompt


@pytest.mark.parametrize("question", [
    "How does BASKET add things?", "Where is loadshopper called?", "What sets firstBackup?", "Is a Shape needed?",
    "What does priceLabel print?", "How is the user found?", "Which service saves people?", "What is in money?",
    "Is Checkout shown first?", "Where do I find web pages?", "What reads config.cjs?",
])
def test_a_question_with_a_js_or_ts_name_or_path_part_is_caught(project: Path, question: str) -> None:
    """Definition names, folder names and file names, each part of `user.service.ts` too, match as whole words."""
    assert _leaks_name(question, source_files(project))


@pytest.mark.parametrize("question", ["How are prices added up?", "Where are labels for weights made?",
                                      "What happens with the items inside?"])
def test_plain_questions_pass_the_name_check(project: Path, question: str) -> None:
    """Words that only contain a name, like `items` or `labels`, are not whole-word matches."""
    assert not _leaks_name(question, source_files(project))


def test_a_leaking_question_is_rewritten_once_and_then_dropped(project: Path) -> None:
    """A question naming a JS function gets one rewrite. One whose rewrite still leaks is dropped."""
    files = source_files(project)
    fixed = write_questions(files, Stub(leak="priceLabel"), seed=1)
    assert fixed and all(item["question"] == "How does the plain case behave?" for item in fixed)

    class StillLeaks(Stub):
        def complete(self, messages: list[dict[str, str]], **options: object) -> str:
            if messages[-1]["content"].startswith("Rewrite "):
                self.prompts.append(messages[-1]["content"])
                return json.dumps({"question": "What does priceLabel do now?"})
            return super().complete(messages, **options)

    model = StillLeaks(leak="priceLabel")
    with pytest.raises(ScoreError, match="only 0 usable questions"):
        write_questions(files, model, seed=1)
    plans = sum(prompt.startswith("Write ") for prompt in model.prompts)
    assert sum(prompt.startswith("Rewrite ") for prompt in model.prompts) == 100 > plans


def test_lines_read_first_file_and_misses_follow_the_ranking(project: Path) -> None:
    """Lines read add up ranked files to the answer. A miss costs every scanned JS and TS line."""
    report = score_project(project, Stub(), Stub(), seed=5)
    sizes = {file.path: file.lines for file in source_files(project)}
    total = sum(sizes.values())

    assert report["question_count"] == 30
    for item in report["questions"]:
        files = source_files(project)
        ranked = ranked_files(json.loads(Stub._guess(guess_prompt(item, files))), files)
        if item["answer_file"] in ranked:
            expected = sum(sizes[path] for path in ranked[:ranked.index(item["answer_file"]) + 1])
        else:
            expected = total
        assert item["lines_read"] == expected
        assert item["first_file_right"] is (ranked[0] == item["answer_file"])
        assert item["missed"] is (item["answer_file"] not in ranked)
    results = report["questions"]
    assert report["first_file_share"] == sum(item["first_file_right"] for item in results) / 30
    assert report["missed_share"] == sum(item["missed"] for item in results) / 30
    assert 0 < report["missed_share"] < 1 and 0 < report["first_file_share"] < 1


def test_answer_files_are_drawn_by_line_count_and_the_same_seed_gives_the_same_score(project: Path) -> None:
    """Draws follow line counts across JS and TS files, and two runs with one seed give identical numbers."""
    files = source_files(project)
    draws = Counter(file.path for file in _pick_files(files, seed=2, count=20_000))
    total = sum(file.lines for file in files)
    for file in files:
        assert abs(draws[file.path] / 20_000 - file.lines / total) < 0.02, file.path

    first = score_project(project, Stub(), Stub(), seed=7)
    second = score_project(project, Stub(), Stub(), seed=7)
    other = score_project(project, Stub(), Stub(), seed=8)
    assert first == second
    assert [item["question"] for item in first["questions"]] != [item["question"] for item in other["questions"]]


def _seams(project: Path, monkeypatch, capsys, model: Stub, *arguments: str) -> tuple[ExitCode, str, str]:
    """Run seams score in the project with a stub configured for both models, so no local server is probed."""
    monkeypatch.chdir(project)
    monkeypatch.setattr(cli, "_model_configs",
                        lambda _settings, _output: {"plan": {"provider": "stub"}, "guess": {"provider": "stub"}})
    monkeypatch.setattr(cli, "load_model", lambda _config: model)
    code = run(["score", *arguments])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_json_alone_on_stdout_and_the_same_numbers_in_the_terminal(project: Path, monkeypatch, capsys) -> None:
    """--format json prints only JSON with the named fields. The terminal shows the two numbers and the count."""
    code, out, _ = _seams(project, monkeypatch, capsys, Stub(), "--seed", "3", "--format", "json")
    assert code is ExitCode.CLEAN
    report = json.loads(out)
    assert set(report["timing"]) == {"elapsed_seconds", "model_seconds", "seams_seconds"}
    assert report["timing"]["elapsed_seconds"] >= report["timing"]["model_seconds"]
    assert {"median_lines_read", "first_file_share", "missed_share", "question_count", "questions"} <= set(report)
    assert 0 <= report["first_file_share"] <= 1 and report["question_count"] == len(report["questions"]) == 30
    assert all(item["answer_file"] in SCANNED for item in report["questions"])

    code, out, _ = _seams(project, monkeypatch, capsys, Stub(), "--seed", "3")
    assert code is ExitCode.CLEAN
    assert "Scored 30 held-out questions" in out
    assert f"Median lines read: {report['median_lines_read']}" in out
    assert f"First-file hit rate: {report['first_file_share']:.1%}" in out
    assert f"Missed questions: {report['missed_share']:.1%}" in out


def test_few_questions_are_marked_and_too_few_stop_with_exit_2(project: Path, monkeypatch, capsys) -> None:
    """Under 30 usable questions the score says what it is based on. Under 10 the run stops with exit 2."""
    code, out, _ = _seams(project, monkeypatch, capsys, Stub(per_file=3), "--seed", "3")
    assert code is ExitCode.CLEAN
    assert "Based on" in out and "questions" in out

    # The first run saved its questions, so only --new-questions makes the plan model write them again.
    code, out, err = _seams(project, monkeypatch, capsys, Stub(per_file=1), "--seed", "3", "--format", "json",
                            "--new-questions")
    assert code is ExitCode.TOOL_ERROR
    assert out == "" and "usable questions" in err


def test_a_long_ts_file_is_cut_to_its_definitions_methods_and_their_comments(tmp_path: Path) -> None:
    """The helper outlines a long file, class methods included, and leaves out every body."""
    _node_or_skip()
    methods = "".join(f"  /** Count the stock in aisle {index}. */\n  aisle{index}(shelf: number): number {{\n"
                      + "    const extra = shelf * 2; // padding that only the body holds\n" * 6
                      + "    return extra;\n  }\n\n" for index in range(120))
    _write(tmp_path, {"stock.ts": f"/** Track the stock on every aisle. */\nexport class Stock {{\n{methods}}}\n"})
    (file,) = source_files(tmp_path)
    assert len(file.text) > PLAN_SOURCE_LIMIT

    prompt = plan_prompt(file, 2)

    assert "export class Stock {" in prompt and "Track the stock on every aisle." in prompt
    assert "  /** Count the stock in aisle 0. */\n  aisle0(shelf: number): number {" in prompt
    assert "padding that only the body holds" not in prompt


def _fake_node(tmp_path: Path) -> tuple[Path, Path]:
    """Return a stand-in Node that leaves a mark when started, and the mark's path."""
    mark = tmp_path / "node-started"
    script = tmp_path / "fake-node"
    script.write_text(f"#!/bin/sh\ntouch '{mark}'\necho not json\n")
    script.chmod(0o755)
    return script, mark


def _python_project(root: Path) -> None:
    """Write a Python project big enough to score."""
    _write(root, {f"pkg/part{number}.py": f'"""Handle part {number}."""\n\n\ndef step_{number}():\n    return 1\n'
                  for number in range(6)})


@pytest.mark.skipif(os.name == "nt", reason="The stand-in Node is a shell script.")
def test_scoring_a_python_project_never_starts_node(tmp_path: Path, monkeypatch, capsys) -> None:
    """A Python project scores without Node. A JS file starts it, and a helper that fails stops with exit 2."""
    project = tmp_path / "project"
    _python_project(project)
    node, mark = _fake_node(tmp_path)
    monkeypatch.setenv("SEAMS_NODE", str(node))

    code, _, err = _seams(project, monkeypatch, capsys, Stub(), "--seed", "1")
    assert code is ExitCode.CLEAN, err
    assert not mark.exists()

    _write(project, {"web/page.js": "// Show the page.\nfunction show() {}\n"})
    code, _, err = _seams(project, monkeypatch, capsys, Stub(), "--seed", "1")
    assert mark.exists()
    assert code is ExitCode.TOOL_ERROR and "JavaScript helper failed" in err


def test_without_node_js_files_are_left_out_of_the_score_with_one_warning(tmp_path: Path, monkeypatch, capsys) -> None:
    """With no Node, a Python project with a stray script still scores, and says once what it left out."""
    project = tmp_path / "project"
    _python_project(project)
    _write(project, {"static/page.js": "// Show the page.\nfunction show() {}\n"})

    def missing() -> str:
        raise NodeMissing("Reading them needs Node 18 or newer.")

    monkeypatch.setattr("codeseams.js_files.js_helper.find_node", missing)
    code, out, err = _seams(project, monkeypatch, capsys, Stub(), "--seed", "1", "--format", "json")

    assert code is ExitCode.CLEAN
    assert err.count("Left out 1 JavaScript or TypeScript files.") == 1 and "Node 18" in err
    report = json.loads(out)
    assert all(item["answer_file"].endswith(".py") for item in report["questions"])
    assert all(item["lines_read"] <= 30 for item in report["questions"])


class Checked(Stub):
    """Name a TS file that does not exist on guess 1, twice. Answer guess 2 in prose, then well on the retry."""

    def __init__(self) -> None:
        super().__init__()
        self.guesses: list[list[dict[str, str]]] = []

    def complete(self, messages: list[dict[str, str]], **options: object) -> str:
        prompt = messages[0]["content"]
        if "\nFILES\n" not in prompt:
            return super().complete(messages, **options)
        self.guesses.append(messages)
        asked = sum(len(item) == 1 for item in self.guesses)
        if asked == 1:
            return '{"files": ["src/missing.ts"]}'
        if asked == 2 and len(messages) == 1:
            return "Open the cart first."
        return self._guess(prompt)


def test_a_ts_answer_is_checked_and_retried_like_a_python_one(project: Path, monkeypatch, capsys) -> None:
    """A missing TS path twice leaves the question out. Prose then a good answer counts. Each retry is one call."""
    model = Checked()
    code, out, _ = _seams(project, monkeypatch, capsys, model, "--seed", "3", "--format", "json")
    report = json.loads(out)
    planning = report["planning_score"]["asked_question_count"]
    assert code is ExitCode.CLEAN and len(model.guesses) == 32 + planning
    assert [item["error"] for item in report["unusable"]] == [
        'The file "src/missing.ts" does not exist in the repository\'s file list.']
    assert report["question_count"] == 29 and report["asked_question_count"] == 30
    assert "The answer is not a JSON object." in model.guesses[3][-1]["content"]
