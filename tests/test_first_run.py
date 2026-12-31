"""Test the first run: `seams score` with no settings finds a local model or prints the structure facts.

Requirements 'Runs with one command and no account' and 'Finds a local model, or works without one'. These tests
run in this process with fake servers on free ports. The installed-package runs are in test_first_run_installed.py.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from model_servers import fake_server, free_port

from codeseams import cli
from codeseams.cli import run
from codeseams.model_commands import local_model
from codeseams.model_commands.local_model import NO_MODEL_HINT, find_local_model

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
PROMPT_WORDS = re.compile(r"(?i)log ?in|sign.?in|sign.?up|e-?mail|api.?key|password|token|account")


def busy(name: str) -> str:
    """Write a function whose cognitive complexity is 16, one over the default budget of 15."""
    checks = "".join(f"    if value == {number}:\n        value += 1\n" for number in range(16))
    return f"def {name}(value):\n{checks}    return value\n"


def facts_repo(root: Path) -> Path:
    """A repo with no Seams settings, 2 functions over budget, 1 file with no purpose line, and a biggest file."""
    root.mkdir()
    (root / "rules.py").write_text('"""Apply the pricing rules."""\n\n\n' + busy("price") + "\n\n" + busy("tax"))
    (root / "loose.py").write_text("def nothing():\n    return None\n")
    (root / "tidy.py").write_text('"""Say hello."""\n\n\ndef hello():\n    return "hello"\n')
    return root


def use_servers(monkeypatch, ollama: str, lm_studio: str, timeout: float = local_model.PROBE_SECONDS) -> None:
    """Point the first run's probes at fake servers instead of the real ports 11434 and 1234."""
    monkeypatch.setattr(cli, "find_local_model", lambda: find_local_model(ollama, lm_studio, timeout))


def dead() -> str:
    return f"http://127.0.0.1:{free_port()}"


# Finds a local model, criterion 1. Found means the model list answers within 2 seconds. Ollama wins.


def test_the_probes_ask_only_the_loopback_address_on_the_two_known_ports() -> None:
    assert local_model.OLLAMA_URL == "http://127.0.0.1:11434"
    assert local_model.LM_STUDIO_URL == "http://127.0.0.1:1234"
    assert local_model.PROBE_SECONDS == 2.0


def test_ollama_wins_when_both_answer_and_lm_studio_is_not_asked() -> None:
    with fake_server("ollama", ["llama3.2:3b"]) as ollama, fake_server("lmstudio", ["qwen3-4b"]) as studio:
        found = find_local_model(ollama.url, studio.url)
    assert found.config == {"provider": "ollama", "base_url": ollama.url, "model": "llama3.2:3b"}
    assert found.label.startswith("Ollama at localhost:") and "llama3.2:3b" in found.label
    assert ollama.seen == ["GET /api/tags"] and studio.seen == []


def test_lm_studio_is_used_when_ollama_is_not_running() -> None:
    with fake_server("lmstudio", ["text-embedding-nomic", "qwen3-4b"]) as studio:
        found = find_local_model(dead(), studio.url)
    assert found.config == {"provider": "openai_compatible", "base_url": f"{studio.url}/v1", "model": "qwen3-4b"}
    assert found.label.startswith("LM Studio at localhost:")


@pytest.mark.parametrize("listing", [None, b"not json", b'{"models": "none"}'], ids=["empty", "garbage", "odd"])
def test_an_ollama_with_no_usable_model_is_not_found_and_lm_studio_is_tried(listing) -> None:
    """Ollama running with nothing pulled, or a broken answer, does not count as found."""
    models = [] if listing is None else None
    with fake_server("ollama", models, listing=listing) as ollama, fake_server("lmstudio", ["phi-4"]) as studio:
        found = find_local_model(ollama.url, studio.url)
    assert found.config["model"] == "phi-4" and studio.seen == ["GET /v1/models"]


def test_embedding_models_are_skipped_since_they_cannot_answer() -> None:
    with fake_server("ollama", ["nomic-embed-text:latest", "gemma3:4b"]) as ollama:
        assert find_local_model(ollama.url, dead()).config["model"] == "gemma3:4b"


def test_a_server_slower_than_two_seconds_is_not_found() -> None:
    with fake_server("ollama", ["llama3.2"], delay=2.6) as ollama:
        started = time.monotonic()
        found = find_local_model(ollama.url, dead())
        elapsed = time.monotonic() - started
    assert found is None and elapsed < 3.0


def test_the_probes_go_straight_to_localhost_and_never_through_a_proxy(monkeypatch) -> None:
    with fake_server("proxy") as proxy, fake_server("ollama", ["llama3.2"]) as ollama:
        for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
            monkeypatch.setenv(name, proxy.url)
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        assert find_local_model(ollama.url, dead()) is not None
    assert proxy.seen == []


# Finds a local model, criterion 2. With nothing listening, the two probes add at most 4 seconds.


def test_nothing_listening_adds_at_most_four_seconds() -> None:
    started = time.monotonic()
    assert find_local_model(dead(), dead()) is None
    assert time.monotonic() - started <= 4.0


# Finds a local model, criteria 3 to 5, and Runs with one command, criterion 1. No settings and no model server:
# the structure facts, one closing sentence, and exit 0.


def test_no_model_prints_the_facts_and_one_closing_sentence_and_exits_0(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(facts_repo(tmp_path / "repo"))
    use_servers(monkeypatch, dead(), dead())
    assert run(["score"]) == 0
    out, err = capsys.readouterr()
    assert "Functions over complexity budget: 2\n  rules.py:price (16)\n  rules.py:tax (16)\n" in out
    assert "Files without a one-line purpose: 1\n  loose.py\n" in out
    assert re.search(r"Largest file: rules\.py has \d+ lines \(\d+\.\d%\)", out)
    assert out.rstrip("\n").splitlines()[-1] == NO_MODEL_HINT
    combined = out + err
    assert combined.count("[tool.seams.model]") == 1 and combined.count("Ollama") == 1
    assert combined.count("LM Studio") == 1
    # The run says it made no model calls. That figure line is the only place the word tokens may appear.
    assert "Model calls: 0. Tokens: 0. Cost: 0.\n" in out
    assert not PROMPT_WORDS.search(combined.replace("Model calls: 0. Tokens: 0. Cost: 0.", ""))


def test_the_closing_hint_is_one_sentence_naming_the_table_and_both_servers() -> None:
    assert len(re.findall(r"[.!?](?:\s|$)", NO_MODEL_HINT)) == 1 and NO_MODEL_HINT.endswith(".")
    for words in ("[tool.seams.model]", "Ollama (localhost:11434)", "LM Studio (localhost:1234)"):
        assert NO_MODEL_HINT.count(words) == 1
    assert ":" not in NO_MODEL_HINT.replace("localhost:", "")


def test_no_model_on_a_python_repo_starts_no_other_program(tmp_path, monkeypatch, capsys) -> None:
    """One language is enough. A Python repo with no model starts no Node or npm, only git to read .gitignore."""
    started: list[object] = []
    real_popen = subprocess.Popen

    def recording_popen(args, *rest, **options):
        started.append(args)
        return real_popen(args, *rest, **options)

    monkeypatch.chdir(facts_repo(tmp_path / "repo"))
    use_servers(monkeypatch, dead(), dead())
    monkeypatch.setattr(subprocess, "Popen", recording_popen)
    assert run(["score"]) == 0
    programs = {Path(str(args[0] if isinstance(args, (list, tuple)) else args).split()[0]).stem for args in started}
    assert programs <= {"git"}
    assert capsys.readouterr().out.rstrip("\n").splitlines()[-1] == NO_MODEL_HINT


def busy_js(name: str) -> str:
    """Write a JavaScript function whose cognitive complexity is 16, one over the default budget of 15."""
    checks = "".join(f"  if (value === {number}) {{ value += 1; }}\n" for number in range(16))
    return f"export function {name}(value: number): number {{\n{checks}  return value;\n}}\n"


def facts_repo_js(root: Path) -> Path:
    """The same repo as facts_repo, written in TypeScript and JavaScript."""
    root.mkdir()
    (root / "rules.ts").write_text("// Apply the pricing rules.\n\n" + busy_js("price") + "\n" + busy_js("tax"))
    (root / "loose.js").write_text("export function nothing() {\n  return null;\n}\n")
    (root / "tidy.ts").write_text('// Say hello.\nexport const hello = (): string => "hello";\n')
    return root


def test_no_model_on_a_ts_repo_prints_the_same_facts_and_one_closing_sentence(tmp_path, monkeypatch, capsys) -> None:
    from codeseams.js_files.js_helper import HelperError, find_node

    try:
        find_node()
    except HelperError:
        pytest.skip("Node is not installed here.")
    monkeypatch.chdir(facts_repo_js(tmp_path / "repo"))
    use_servers(monkeypatch, dead(), dead())
    assert run(["score"]) == 0
    out, err = capsys.readouterr()
    assert "Functions over complexity budget: 2\n  rules.ts:price (16)\n  rules.ts:tax (16)\n" in out
    assert "Files without a one-line purpose: 1\n  loose.js\n" in out
    assert re.search(r"Largest file: rules\.ts has \d+ lines \(\d+\.\d%\)", out)
    assert out.rstrip("\n").splitlines()[-1] == NO_MODEL_HINT
    assert (out + err).count(NO_MODEL_HINT) == 1 and (out + err).count("[tool.seams.model]") == 1


def test_no_model_with_json_keeps_stdout_json_and_puts_the_sentence_on_stderr(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(facts_repo(tmp_path / "repo"))
    use_servers(monkeypatch, dead(), dead())
    assert run(["score", "--format", "json"]) == 0
    out, err = capsys.readouterr()
    facts = json.loads(out)
    assert [item["function"] for item in facts["functions_over_complexity"]] == ["rules.py:price", "rules.py:tax"]
    assert facts["files_without_purpose"] == ["loose.py"]
    assert err.strip() == NO_MODEL_HINT


# Runs with one command, criterion 1. With a local model found, the same command prints the score.


def scored_repo(root: Path) -> Path:
    """The Python shop fixture with its Seams settings taken away."""
    shutil.copytree(FIXTURES / "alone_py", root, ignore=shutil.ignore_patterns("seams.toml"))
    return root


def test_a_found_ollama_scores_the_repo_and_names_the_server(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(scored_repo(tmp_path / "repo"))
    with fake_server("ollama", ["llama3.2:3b"]) as ollama:
        use_servers(monkeypatch, ollama.url, dead())
        assert run(["score", "--seed", "1"]) == 0
    out, err = capsys.readouterr()
    assert "Median lines read:" in out and "First-file hit rate:" in out and "Model ollama/llama3.2:3b (guess)" in out.splitlines()
    assert re.fullmatch(r"Using Ollama at localhost:\d+ with the model llama3\.2:3b, found on this machine since "
                        r"no model is set in \[tool\.seams\.model\]\.", err.splitlines()[0])
    assert re.fullmatch(r"This should take about [\d,]+ tokens with ollama/llama3\.2:3b\.", err.splitlines()[1])
    assert set(ollama.seen) == {"GET /api/tags", "POST /api/chat"}


def test_a_found_lm_studio_scores_the_repo(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(scored_repo(tmp_path / "repo"))
    with fake_server("lmstudio", ["qwen3-4b"]) as studio:
        use_servers(monkeypatch, dead(), studio.url)
        assert run(["score", "--seed", "1", "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["model"] == "openai_compatible:qwen3-4b"
    assert report["question_count"] >= 10
    assert set(studio.seen) == {"GET /v1/models", "POST /v1/chat/completions"}


# Finds a local model, criterion 6. A configured model that does not answer is never swapped for a local one.


def test_a_configured_model_that_fails_stops_with_exit_2_and_nothing_is_probed(tmp_path, monkeypatch, capsys) -> None:
    repo = scored_repo(tmp_path / "repo")
    (repo / "seams.toml").write_text(f'[model]\nprovider = "ollama"\nbase_url = "{dead()}"\nmodel = "gone"\n')
    monkeypatch.chdir(repo)
    with fake_server("ollama", ["llama3.2"]) as ollama, fake_server("lmstudio", ["qwen3-4b"]) as studio:
        use_servers(monkeypatch, ollama.url, studio.url)
        assert run(["score"]) == 2
    assert ollama.seen == [] and studio.seen == []
    err = capsys.readouterr().err
    assert err.splitlines()[1].startswith("Score error:") and "Using" not in err


def test_a_cloud_model_with_its_key_missing_names_the_variable_and_asks_for_nothing(tmp_path, monkeypatch,
                                                                                    capsys) -> None:
    repo = scored_repo(tmp_path / "repo")
    (repo / "seams.toml").write_text('[model]\nprovider = "anthropic"\nmodel = "claude-haiku-5-5"\n'
                                     'api_key_env = "SEAMS_TEST_MISSING_KEY"\n')
    monkeypatch.chdir(repo)
    monkeypatch.delenv("SEAMS_TEST_MISSING_KEY", raising=False)
    use_servers(monkeypatch, dead(), dead())
    assert run(["score"]) == 2
    err = capsys.readouterr().err
    assert "SEAMS_TEST_MISSING_KEY" in err and "?" not in err


def test_a_model_table_that_cannot_be_used_is_a_settings_error_not_a_crash(tmp_path, monkeypatch, capsys) -> None:
    repo = scored_repo(tmp_path / "repo")
    (repo / "seams.toml").write_text('[model]\nprovider = "ollama"\nbase_url = "http://127.0.0.1:9"\nmodel = "a"\n\n'
                                     '[model.guess]\nprovider = "openai_compatible"\nmodel = "b"\n')
    monkeypatch.chdir(repo)
    use_servers(monkeypatch, dead(), dead())
    assert run(["score"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("Settings error:") and "base_url" in err and "Traceback" not in err


# Runs with one command, criterion 5. README.md opens with the two commands.


def test_the_first_fenced_block_in_the_readme_is_exactly_the_two_commands() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    block = re.search(r"^```[^\n]*\n(.*?)^```", text, re.MULTILINE | re.DOTALL)
    assert block is not None
    assert block.group(1).splitlines() == ["uvx codeseams score", "npx -y codeseams score"]
    assert text.index("```") < text.index("\n## ")


def test_uvx_finds_a_script_named_after_the_package() -> None:
    """`uvx codeseams` runs the script called codeseams, so the wheel must have one."""
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'codeseams = "codeseams.__main__:main"' in text and 'seams = "codeseams.__main__:main"' in text
    package = json.loads((ROOT / "npm" / "package.json").read_text(encoding="utf-8"))
    assert package["name"] == "codeseams" and "codeseams" in package["bin"]
