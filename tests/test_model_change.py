"""Test that seams check and the MCP check tool compare with a baseline only when one model made both."""

from __future__ import annotations

import io
import json
import re
import shutil
import sys
from pathlib import Path

import pytest
from model_servers import FIXTURES, fake_server
from test_first_run import dead, scored_repo, use_servers
from test_score_names_model import _install_stub, _stub, repo
from test_score_outputs_name_model import _requests

import codeseams.js_files.js_helper
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError, find_node
from codeseams.model_rules.model_change import gate, same

__all__ = ["repo"]  # The fixture, imported so pytest finds it here.

BASELINE = Path(".seams/baseline.json")
DIGEST_A = "sha256:" + "a1" * 32
DIGEST_B = "sha256:" + "b2" * 32
REFUSAL = re.compile(r"Seams will not compare with the baseline in \.seams/baseline\.json because it was made with "
                     r"(?P<was>.+) and this check uses (?P<uses>.+), so run seams baseline again or pass "
                     r"--allow-model-change\.")
NOTE = "The scores come from different models. The baseline was made with {was} and this check uses {uses}."


def _seams(arguments: list[str], capsys) -> tuple[ExitCode, str, str]:
    code = run(arguments)
    out, err = capsys.readouterr()
    return code, out, err


def _baseline(capsys) -> dict:
    code, _, err = _seams(["baseline", "--seed", "1"], capsys)
    assert code is ExitCode.CLEAN, err
    return json.loads(BASELINE.read_text())


def _refused(code: ExitCode, out: str, err: str) -> re.Match:
    """Check one refusal. Exit 2, nothing on stdout, and one sentence alone on stderr."""
    assert code is ExitCode.TOOL_ERROR and out == ""
    found = REFUSAL.fullmatch(err.strip())
    assert found, err
    return found


# Criterion 1. Provider, name with its tag, and digest identify a model. A change in any of them is different.


def _entry(provider: str = "ollama", name: str = "gemma3:4b", digest: str | None = None) -> dict:
    return {"provider": provider, "name": name, "step": "guess", **({"digest": digest} if digest else {})}


@pytest.mark.parametrize("other", [_entry(provider="openai_compatible"), _entry(name="gemma3:12b"),
                                   _entry(name="gemma3"), _entry(digest=DIGEST_B)])
def test_a_change_of_provider_name_tag_or_digest_is_a_different_model(other: dict) -> None:
    assert not same(_entry(digest=DIGEST_A), other)


def test_one_model_is_the_same_with_an_implicit_latest_tag_or_with_a_digest_on_one_side_only() -> None:
    assert same(_entry(name="gemma3"), _entry(name="gemma3:latest"))
    assert same(_entry(digest=DIGEST_A), _entry())
    assert same(_entry(digest=DIGEST_A), _entry(digest=DIGEST_A))
    assert not same(_entry("stub", "stub-1"), _entry("stub", "stub-1:latest"))  # Only Ollama means latest.


@pytest.mark.parametrize("change", ['model = "stub-2"', 'model = "stub-1:q8"'])
def test_check_refuses_when_the_name_or_tag_changes(repo: Path, capsys, change: str) -> None:
    _stub(repo, "stub-1")
    _baseline(capsys)
    (repo / "pyproject.toml").write_text(f'[tool.seams.model]\nprovider = "stub"\n{change}\n')
    found = _refused(*_seams(["check"], capsys))
    assert found["was"] == "stub/stub-1" and found["uses"] == "stub/" + change.split('"')[1]


def test_check_refuses_when_the_provider_changes_for_one_step(repo: Path, capsys) -> None:
    _stub(repo, "stub-1")
    _baseline(capsys)
    _stub(repo, "stub-1", '\n[tool.seams.model.guess]\nprovider = "command"\nargv = ["stub-1"]\n')
    found = _refused(*_seams(["check"], capsys))
    assert found["was"] == "stub/stub-1"
    assert found["uses"] == "stub/stub-1 for plan and command/stub-1 for guess"


@pytest.fixture
def plain_repo(tmp_path: Path, monkeypatch) -> Path:
    """The Python shop fixture as the working folder with the built-in providers and no local model server."""
    use_servers(monkeypatch, dead(), dead())
    root = scored_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    return root


def _ollama(root: Path, url: str, model: str = "gemma3") -> None:
    (root / "pyproject.toml").write_text(f'[tool.seams.model]\nprovider = "ollama"\nbase_url = "{url}"\n'
                                         f'model = "{model}"\n')


def _listing(digest: str) -> bytes:
    return json.dumps({"models": [{"name": "gemma3:latest", "model": "gemma3:latest", "digest": digest}]}).encode()


def test_the_baseline_records_the_ollama_digest_and_a_new_digest_is_refused(plain_repo: Path, capsys) -> None:
    repo = plain_repo
    with fake_server("ollama", listing=_listing(DIGEST_A)) as server:
        _ollama(repo, server.url)
        saved = _baseline(capsys)
        assert saved["models"] == [{"provider": "ollama", "name": "gemma3", "step": step, "digest": DIGEST_A}
                                   for step in ("plan", "guess")]
        server.seen.clear()
        code, out, err = _seams(["check"], capsys)
        assert code is ExitCode.CLEAN and "No new problem beyond the baseline" in out and err == ""
        assert set(server.seen) == {"GET /api/tags"}  # The check asks for the digest and calls no model.
        _ollama(repo, server.url, "gemma3:latest")
        assert _seams(["check"], capsys)[0] is ExitCode.CLEAN  # No tag means latest, as in Ollama.
        server.listing = _listing(DIGEST_B)  # The same name, pulled again with new weights.
        found = _refused(*_seams(["check"], capsys))
    assert found["was"] == "ollama/gemma3@" + "a1" * 6 and found["uses"] == "ollama/gemma3:latest@" + "b2" * 6


def test_an_ollama_that_reports_no_digest_now_compares_by_provider_and_name(plain_repo: Path, capsys) -> None:
    repo = plain_repo
    with fake_server("ollama", listing=_listing(DIGEST_A)) as server:
        _ollama(repo, server.url)
        _baseline(capsys)
    _ollama(repo, dead())
    code, out, _ = _seams(["check"], capsys)
    assert code is ExitCode.CLEAN and "No new problem beyond the baseline" in out


# Criterion 2. A refusal exits 2, names both models in one sentence and never falls back to a pass.


def test_a_refusal_exits_2_with_one_sentence_naming_both_models_and_nothing_on_stdout(repo: Path, capsys) -> None:
    _stub(repo, "stub-1")
    _baseline(capsys)
    _stub(repo, "stub-2")
    code, out, err = _seams(["check"], capsys)
    found = _refused(code, out, err)
    assert (found["was"], found["uses"]) == ("stub/stub-1", "stub/stub-2")
    assert len(err.strip().splitlines()) == 1 and not re.search(r"[.!?] ", err.strip())  # One sentence.


def test_a_refusal_holds_even_when_the_code_has_no_new_problem_or_has_new_ones(repo: Path, capsys) -> None:
    _stub(repo, "stub-1")
    _baseline(capsys)
    _stub(repo, "stub-2")
    _refused(*_seams(["check"], capsys))
    (repo / "added.py").write_text("x = 1\n")  # A new problem does not turn the refusal into exit 1 either.
    _refused(*_seams(["check"], capsys))


# Criterion 3. The same model compares as usual.


def test_the_same_model_compares_as_usual_with_no_refusal(repo: Path, capsys) -> None:
    _stub(repo, "stub-1")
    _baseline(capsys)
    code, out, err = _seams(["check"], capsys)
    assert code is ExitCode.CLEAN and "No new problem beyond the baseline" in out
    assert "will not compare" not in out + err and "different models" not in out + err
    (repo / "added.py").write_text("x = 1\n")
    code, out, _ = _seams(["check"], capsys)
    assert code is ExitCode.PROBLEMS_FOUND and "New problem. added.py has no one-line purpose." in out


def test_with_no_model_set_the_check_compares_structure_alone_and_refuses_nothing(repo: Path, capsys) -> None:
    _stub(repo, "stub-1")
    _baseline(capsys)
    (repo / "pyproject.toml").write_text("")
    code, out, err = _seams(["check"], capsys)
    assert code is ExitCode.CLEAN and "will not compare" not in out + err


# Criterion 4. With --allow-model-change the comparison runs and says the scores come from different models.


def test_allow_model_change_runs_the_comparison_and_says_the_models_differ(repo: Path, capsys) -> None:
    _stub(repo, "stub-1")
    _baseline(capsys)
    _stub(repo, "stub-2")
    code, out, err = _seams(["check", "--allow-model-change"], capsys)
    assert code is ExitCode.CLEAN, err
    assert NOTE.format(was="stub/stub-1", uses="stub/stub-2") in out.splitlines()
    assert "No new problem beyond the baseline" in out
    (repo / "added.py").write_text("x = 1\n")
    code, out, _ = _seams(["check", "--allow-model-change"], capsys)
    assert code is ExitCode.PROBLEMS_FOUND and "New problem. added.py has no one-line purpose." in out
    assert NOTE.format(was="stub/stub-1", uses="stub/stub-2") in out.splitlines()


def test_allow_model_change_with_the_same_model_adds_no_note(repo: Path, capsys) -> None:
    _stub(repo, "stub-1")
    _baseline(capsys)
    code, out, _ = _seams(["check", "--allow-model-change"], capsys)
    assert code is ExitCode.CLEAN and "different models" not in out


def test_the_help_names_the_flag_for_check_and_mcp(capsys) -> None:
    for command in ("check", "mcp"):
        run([command, "--help"])
        shown = capsys.readouterr().out
        assert "--allow-model-change" in shown and "not built yet" not in shown


# Criterion 5. A baseline with no model recorded counts as made by a different model.


def test_a_baseline_with_no_models_field_is_refused_and_allowed_with_the_flag(repo: Path, capsys) -> None:
    _stub(repo, "stub-1")
    saved = _baseline(capsys)
    del saved["models"]
    BASELINE.write_text(json.dumps(saved))
    found = _refused(*_seams(["check"], capsys))
    assert (found["was"], found["uses"]) == ("a model it did not record", "stub/stub-1")
    code, out, _ = _seams(["check", "--allow-model-change"], capsys)
    assert code is ExitCode.CLEAN and NOTE.format(was="a model it did not record", uses="stub/stub-1") in out


def test_a_baseline_made_with_no_model_still_compares_once_a_model_is_set(repo: Path, capsys) -> None:
    saved = _baseline(capsys)  # No model set and none found, so the baseline says models [] and holds no score.
    assert saved["models"] == []
    _stub(repo, "stub-1")
    code, out, err = _seams(["check"], capsys)
    assert code is ExitCode.CLEAN and "No new problem beyond the baseline" in out and "will not compare" not in out + err
    (repo / "added.py").write_text("x = 1\n")  # The structure is still held to the baseline.
    assert _seams(["check"], capsys)[0] is ExitCode.PROBLEMS_FOUND


def test_a_baseline_that_recorded_only_one_step_is_refused() -> None:
    saved = {"problems": [], "models": [{"provider": "stub", "name": "stub-1", "step": "plan"}]}
    current = [{"provider": "stub", "name": "stub-1", "step": step} for step in ("plan", "guess")]
    decided = gate(saved, current, False)
    assert decided.status == "refused"
    assert "made with stub/stub-1 for plan and a model it did not record for guess" in decided.sentence


# Criterion 6. The MCP check tool returns the refusal as a fail result with the same reason.


def _check_change(monkeypatch, capsys, options: tuple[str, ...] = (), arguments: dict | None = None) -> dict:
    monkeypatch.setattr(sys, "stdin", io.StringIO(_requests([("check_change", arguments or {})])))
    assert run(["mcp", *options]) is ExitCode.CLEAN
    answer = json.loads(capsys.readouterr().out.splitlines()[-1])
    return answer["result"]


def test_mcp_check_change_returns_the_refusal_as_a_fail_result_with_the_check_sentence(repo: Path, monkeypatch,
                                                                                       capsys) -> None:
    _stub(repo, "stub-1")
    _baseline(capsys)
    _stub(repo, "stub-2")
    _, _, sentence = _seams(["check"], capsys)
    result = _check_change(monkeypatch, capsys)
    content = result["structuredContent"]
    assert result["isError"] is False  # A normal tool result, not a transport or tool error.
    assert content["result"] == "fail" and content["reasons"] == [sentence.strip()]
    assert content["refused"] == sentence.strip() and content["new_problems"] == []
    assert content["model_change"]["status"] == "refused"
    assert [item["name"] for item in content["model_change"]["current"]] == ["stub-2", "stub-2"]


def test_an_agent_cannot_allow_the_model_change_itself(repo: Path, monkeypatch, capsys) -> None:
    _stub(repo, "stub-1")
    _baseline(capsys)
    _stub(repo, "stub-2")
    sneaky = {"allow_model_change": True, "ref": None}
    assert _check_change(monkeypatch, capsys, arguments=sneaky)["structuredContent"]["result"] == "fail"


def test_mcp_started_with_allow_model_change_compares_and_carries_the_note(repo: Path, monkeypatch, capsys) -> None:
    _stub(repo, "stub-1")
    _baseline(capsys)
    _stub(repo, "stub-2")
    content = _check_change(monkeypatch, capsys, ("--allow-model-change",))["structuredContent"]
    assert content["result"] == "pass" and content["reasons"] == []
    assert content["model_change"]["status"] == "allowed"
    assert content["model_change"]["sentence"] == NOTE.format(was="stub/stub-1", uses="stub/stub-2")


def test_mcp_check_change_at_a_git_ref_is_refused_the_same_way(repo: Path, monkeypatch, capsys) -> None:
    import subprocess

    _stub(repo, "stub-1")
    _baseline(capsys)
    for command in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
        subprocess.run(["git", *command], cwd=repo, check=True, capture_output=True)
    _stub(repo, "stub-2")
    content = _check_change(monkeypatch, capsys, arguments={"ref": "HEAD"})["structuredContent"]
    assert content["result"] == "fail" and REFUSAL.fullmatch(content["reasons"][0])


# Both languages. A TypeScript repo gets the same gate, and a Python check never starts Node.


def test_a_typescript_repo_gets_the_same_refusal_and_comparison(tmp_path: Path, monkeypatch, capsys) -> None:
    try:
        find_node()
    except HelperError:
        pytest.skip("Node is not installed here.")
    _install_stub(monkeypatch)
    root = tmp_path / "ts"
    shutil.copytree(FIXTURES / "js_plan", root)
    monkeypatch.chdir(root)
    (root / "seams.toml").write_text('[model]\nprovider = "stub"\nmodel = "stub-1"\n')
    _baseline(capsys)
    assert _seams(["check"], capsys)[0] is ExitCode.CLEAN
    (root / "seams.toml").write_text('[model]\nprovider = "stub"\nmodel = "stub-2"\n')
    started: list[str] = []
    real = codeseams.js_files.js_helper.find_node
    monkeypatch.setattr(codeseams.js_files.js_helper, "find_node", lambda: started.append("node") or real())
    found = _refused(*_seams(["check"], capsys))
    assert (found["was"], found["uses"]) == ("stub/stub-1", "stub/stub-2") and started == []
    code, out, _ = _seams(["check", "--allow-model-change"], capsys)
    assert code is ExitCode.CLEAN and NOTE.format(was="stub/stub-1", uses="stub/stub-2") in out


def test_a_python_check_with_a_model_set_never_starts_node(repo: Path, monkeypatch, capsys) -> None:
    _stub(repo, "stub-1")
    _baseline(capsys)
    started: list[str] = []
    monkeypatch.setattr(codeseams.js_files.js_helper, "find_node", lambda: started.append("node") or "node")
    for arguments in (["check"], ["check", "--allow-model-change"]):
        assert _seams(arguments, capsys)[0] is ExitCode.CLEAN
    _stub(repo, "stub-2")
    _refused(*_seams(["check"], capsys))
    assert started == []
