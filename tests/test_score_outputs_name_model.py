"""Test that the HTML report, the saved baseline and the MCP results name the models behind them, and nothing more."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from test_score_names_model import SECRET_URL, SECRET_VALUE, STUB_LINES, _install_stub, _pairs, _run, _stub, repo

from codeseams.cli import run
from codeseams.exits import ExitCode

__all__ = ["repo"]  # The fixture, imported so pytest finds it here.

SRC = Path(__file__).resolve().parents[1] / "src"
FAKE_MODEL = Path(__file__).parent / "fixtures" / "fake_command_model.py"
STUB_BOTH = [("plan", "stub", "stub-1"), ("guess", "stub", "stub-1")]


def _model_lines(text: str) -> list[str]:
    return re.findall(r"Model [^<\n]+", text)


def _code(arguments: list[str], capsys) -> tuple[ExitCode, str, str]:
    code = run(arguments)
    out, err = capsys.readouterr()
    return code, out, err


# The HTML report. Criteria 1, 2 and 6 for the report, and criterion 3 for a report made with no model.


def test_a_stub_score_names_stub_and_stub_1_in_the_html_report(repo: Path, capsys) -> None:
    _stub(repo)
    out, _ = _run(["score", "--seed", "1"], capsys)
    assert "Report written to seams-report.html." in out.splitlines()
    page = (repo / "seams-report.html").read_text()
    assert _model_lines(page) == STUB_LINES
    for section in ('id="score"', 'id="worst"', 'id="facts"', 'id="models"'):
        assert section in page
    assert re.search(r"A newcomer reads about \d+ lines to find this\.", page)


def test_the_json_score_keeps_stdout_json_and_writes_the_report_where_asked(repo: Path, capsys) -> None:
    _stub(repo, extra='\n[tool.seams.model.guess]\nmodel = "stub-2"\n')
    out, err = _run(["score", "--format", "json", "--seed", "1", "--report", "out/share.html"], capsys)
    report = json.loads(out)
    assert _pairs(report["models"]) == [("plan", "stub", "stub-1"), ("guess", "stub", "stub-2")]
    assert report["report_file"] == "out/share.html" and "Report written" not in err
    page = (repo / "out/share.html").read_text()
    assert _model_lines(page) == ["Model stub/stub-1 (plan)", "Model stub/stub-2 (guess)"]


def test_the_report_is_one_file_with_no_url_and_no_home_path(repo: Path, capsys) -> None:
    _stub(repo)
    _run(["score", "--seed", "1"], capsys)
    page = (repo / "seams-report.html").read_text()
    assert not re.search(r"https?:|//[A-Za-z]|src=|href=", page)
    assert str(Path.home()) not in page and str(repo) not in page


def test_a_score_with_no_model_writes_a_report_that_shows_model_none(repo: Path, capsys) -> None:
    _run(["score"], capsys)
    page = (repo / "seams-report.html").read_text()
    assert _model_lines(page) == ["Model none"] and "no score" in page


def test_the_facts_alone_write_no_report(repo: Path, capsys) -> None:
    _run(["score", "--facts"], capsys)
    assert not (repo / "seams-report.html").exists()


# The saved baseline. Criteria 1 and 2 for the baseline, criterion 4 for reading it back, criterion 3 for no model.


def test_a_stub_baseline_saves_stub_and_stub_1_and_says_them(repo: Path, capsys) -> None:
    _stub(repo)
    out, _ = _run(["baseline", "--seed", "1"], capsys)
    assert out.splitlines()[0].startswith("Wrote .seams/baseline.json with ")
    assert _model_lines(out) == STUB_LINES
    saved = json.loads((repo / ".seams/baseline.json").read_text())
    assert saved["models"] == [{"provider": "stub", "name": "stub-1", "step": step} for step in ("plan", "guess")]
    assert saved["score"]["question_count"] > 0
    keys = [(item["rule"], item["file"], item["symbol"]) for item in saved["problems"]]
    assert keys == sorted(keys)


def test_a_baseline_read_back_keeps_the_model_that_made_it_after_the_config_changes(repo: Path, capsys) -> None:
    _stub(repo, "stub-1")
    _run(["baseline", "--seed", "1"], capsys)
    _stub(repo, "stub-2")
    shown = json.loads(_run(["baseline", "--show", "--format", "json"], capsys)[0])
    assert _pairs(shown["models"]) == STUB_BOTH
    assert all(item["saved_in"] == ".seams/baseline.json" for item in shown["models"])
    out, _ = _run(["baseline", "--show"], capsys)
    assert _model_lines(out) == STUB_LINES and "stub-2" not in out
    out, _ = _run(["check", "--allow-model-change"], capsys)  # stub-2 is set now, so a plain check refuses.
    assert _model_lines(out) == STUB_LINES and "No new problem beyond the baseline" in out


def test_a_baseline_with_no_model_says_model_none(repo: Path, capsys) -> None:
    out, _ = _run(["baseline"], capsys)
    assert _model_lines(out) == ["Model none"]
    saved = json.loads((repo / ".seams/baseline.json").read_text())
    assert saved["models"] == [] and saved["score"] is None
    assert _model_lines(_run(["baseline", "--show"], capsys)[0]) == ["Model none"]


def test_a_baseline_that_recorded_no_models_shows_model_unknown(repo: Path, capsys) -> None:
    _stub(repo)
    _run(["baseline", "--seed", "1"], capsys)
    path = repo / ".seams/baseline.json"
    saved = json.loads(path.read_text())
    del saved["models"]
    path.write_text(json.dumps(saved))
    out, _ = _run(["baseline", "--show"], capsys)
    assert _model_lines(out) == ["Model unknown (plan)", "Model unknown (guess)"]


def test_check_fails_on_a_new_problem_and_stops_on_a_broken_baseline(repo: Path, capsys) -> None:
    _run(["baseline"], capsys)
    (repo / "added.py").write_text("x = 1\n")  # No one-line purpose, so a new problem.
    code, out, _ = _code(["check"], capsys)
    assert code is ExitCode.PROBLEMS_FOUND and "New problem. added.py has no one-line purpose." in out
    (repo / ".seams/baseline.json").write_text("{not json")
    code, _, err = _code(["check"], capsys)
    assert code is ExitCode.TOOL_ERROR and "cannot be read" in err


# MCP results. Criteria 1 and 2 for MCP, criterion 3 for list_modules, criterion 4 for check_change.


def _requests(calls: list[tuple[str, dict]]) -> str:
    messages = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}]
    messages += [{"jsonrpc": "2.0", "id": index, "method": "tools/call", "params": {"name": name, "arguments": args}}
                 for index, (name, args) in enumerate(calls, 2)]
    return "".join(json.dumps(message) + "\n" for message in messages)


def _tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file() and ".seams/local" not in item.as_posix()):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()


ALL_THREE = [("find_code", {"question": "Where is the price of an order worked out?"}), ("list_modules", {}),
             ("check_change", {})]


def _serve(monkeypatch, capsys, calls: list[tuple[str, dict]], options: tuple[str, ...] = ()) -> dict[int, dict]:
    monkeypatch.setattr(sys, "stdin", io.StringIO(_requests(calls)))
    assert run(["mcp", *options]) is ExitCode.CLEAN
    out, _ = capsys.readouterr()
    return {answer["id"]: answer for answer in map(json.loads, out.splitlines())}


def test_mcp_results_name_the_models_behind_them_and_leave_the_tree_unchanged(repo: Path, monkeypatch,
                                                                              capsys) -> None:
    _stub(repo, "stub-1")
    _run(["baseline", "--seed", "1"], capsys)
    _stub(repo, "stub-2")
    before = _tree_hash(repo)
    answers = _serve(monkeypatch, capsys, ALL_THREE, ("--allow-model-change",))  # stub-2 is set now.
    assert _tree_hash(repo) == before
    assert [tool["name"] for tool in answers[1]["result"]["tools"]] == ["find_code", "list_modules", "check_change"]
    found, listed, checked = (answers[index]["result"] for index in (2, 3, 4))
    assert not any(result["isError"] for result in (found, listed, checked))
    assert _pairs(found["structuredContent"]["models"]) == [("guess", "stub", "stub-2")]
    assert 1 <= len(found["structuredContent"]["files"]) <= 10
    assert listed["structuredContent"]["models"] == []
    assert checked["structuredContent"]["result"] == "pass"
    assert _pairs(checked["structuredContent"]["models"]) == STUB_BOTH  # The baseline's, not the configured stub-2.
    assert json.loads(found["content"][0]["text"]) == found["structuredContent"]


def test_mcp_find_code_with_no_model_fails_plainly_and_names_none(repo: Path, monkeypatch, capsys) -> None:
    answers = _serve(monkeypatch, capsys, ALL_THREE[:1])
    result = answers[2]["result"]
    assert result["isError"] and result["structuredContent"]["models"] == []
    assert "find_code needs a model" in result["structuredContent"]["error"]


def test_the_mcp_protocol_lists_the_tools_and_calls_each_one_in_a_real_process(tmp_path: Path, monkeypatch) -> None:
    from test_first_run import scored_repo

    _install_stub(monkeypatch)
    root = scored_repo(tmp_path / "repo")
    argv = json.dumps([sys.executable, str(FAKE_MODEL), "1000000"])
    (root / "pyproject.toml").write_text(f'[tool.seams.model]\nprovider = "command"\nargv = {argv}\n')
    environment = {**os.environ, "PYTHONPATH": str(SRC)}
    done = subprocess.run([sys.executable, "-m", "codeseams", "mcp"], cwd=root, input=_requests(ALL_THREE),
                          capture_output=True, text=True, env=environment, timeout=120, check=False)
    assert done.returncode == 0, done.stderr
    answers = {answer["id"]: answer for answer in map(json.loads, done.stdout.splitlines())}
    assert sorted(answers) == [0, 1, 2, 3, 4]
    assert _pairs(answers[2]["result"]["structuredContent"]["models"]) == [("guess", "command", Path(sys.executable).name)]
    assert answers[3]["result"]["structuredContent"]["modules"]
    assert answers[4]["result"]["structuredContent"]["result"] == "pass"


# Criterion 5 for the new outputs. No key, base URL or path reaches the report, the baseline or an MCP result.


def test_no_key_base_url_or_path_appears_in_the_report_the_baseline_or_mcp(repo: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("SEAMS_SENTINEL_KEY", SECRET_VALUE)
    model_path = str(Path.home() / "models" / "stub-1.gguf")
    _stub(repo, model_path, f'base_url = "{SECRET_URL}"\napi_key_env = "SEAMS_SENTINEL_KEY"\n')
    outputs = list(_run(["score", "--seed", "1"], capsys)) + list(_run(["baseline", "--seed", "1"], capsys))
    outputs += list(_run(["baseline", "--show", "--format", "json"], capsys)) + list(_run(["check"], capsys))
    monkeypatch.setattr(sys, "stdin", io.StringIO(_requests(ALL_THREE)))
    assert run(["mcp"]) is ExitCode.CLEAN
    outputs += list(capsys.readouterr())
    outputs += [(repo / "seams-report.html").read_text(), (repo / ".seams/baseline.json").read_text()]
    joined = "\n".join(outputs)
    assert "Model stub/stub-1.gguf (guess)" in joined and "stub-1.gguf" in (repo / ".seams/baseline.json").read_text()
    for secret in (SECRET_VALUE, SECRET_URL, "sentinel-host", model_path, "/models/", "SEAMS_SENTINEL_KEY"):
        assert secret not in joined


@pytest.mark.parametrize("command", [["baseline", "--show"], ["check"]])
def test_reading_a_missing_baseline_never_names_the_configured_model(repo: Path, capsys, command) -> None:
    _stub(repo)
    code, out, err = _code(command, capsys)
    assert "stub-1" not in out + err
    assert code is (ExitCode.TOOL_ERROR if command[0] == "baseline" else ExitCode.CLEAN)
