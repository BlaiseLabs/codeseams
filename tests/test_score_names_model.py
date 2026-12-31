"""Test that every score names the provider and model behind each step, and nothing more."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from model_servers import FIXTURES
from test_first_run import dead, scored_repo, use_servers
from test_plan_guess_models import Logged

import codeseams.model_rules.model_settings
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.model_rules.model_names import lines, read_back, safe_name
from codeseams.models import registry
from codeseams.models.api import PROVIDER_API_VERSION

SECRET_VALUE = "sk-sentinel-0123456789abcdef0123456789"
SECRET_URL = "http://sentinel-host.invalid:9911/v1"


class StubProvider(Logged):
    """The plug-in provider `stub`. It answers each Seams prompt like the fake command model, with no network."""

    SEAMS_PROVIDER_API = PROVIDER_API_VERSION
    schema_support = "none"
    context_tokens = 128000

    def __init__(self, **options: object) -> None:
        super().__init__(dict(options), [])


class _Point:
    """An installed `seams.models` entry point named stub."""

    name, value = "stub", "tests:StubProvider"

    @staticmethod
    def load() -> type[StubProvider]:
        return StubProvider


def _install_stub(monkeypatch) -> None:
    """Install the stub provider as a seams.models entry point, and keep any local model server out."""
    points = lambda *, group: [_Point] if group == "seams.models" else []
    monkeypatch.setattr(registry, "entry_points", points)
    monkeypatch.setattr(codeseams.model_rules.model_settings, "entry_points", points)
    use_servers(monkeypatch, dead(), dead())


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    """The Python shop fixture as the working folder, the stub provider installed and no local model server."""
    _install_stub(monkeypatch)
    root = scored_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    return root


def _stub(root: Path, model: str = "stub-1", extra: str = "") -> None:
    (root / "pyproject.toml").write_text(f'[tool.seams.model]\nprovider = "stub"\nmodel = "{model}"\n{extra}')


def _run(arguments: list[str], capsys) -> tuple[str, str]:
    code = run(arguments)
    out, err = capsys.readouterr()
    assert code is ExitCode.CLEAN, err
    return out, err


def _pairs(models: list[dict]) -> list[tuple[str, str, str]]:
    return [(item["step"], item["provider"], item["name"]) for item in models]


STUB_BOTH = [("plan", "stub", "stub-1"), ("guess", "stub", "stub-1")]
STUB_LINES = ["Model stub/stub-1 (plan)", "Model stub/stub-1 (guess)"]


# Criteria 2 and 6. A score made with the stub provider names stub and stub-1 in the JSON and in the report.


def test_a_stub_score_names_stub_and_stub_1_in_the_json_and_the_report(repo: Path, capsys) -> None:
    _stub(repo)
    out, _ = _run(["score", "--format", "json", "--seed", "1"], capsys)
    report = json.loads(out)
    assert _pairs(report["models"]) == STUB_BOTH
    assert all(isinstance(item[key], str) and item[key] for item in report["models"]
               for key in ("provider", "name", "step"))
    out, _ = _run(["score", "--seed", "1"], capsys)
    assert [line for line in out.splitlines() if line.startswith("Model ")] == STUB_LINES


def test_two_steps_with_two_models_give_two_entries_and_two_lines(repo: Path, capsys) -> None:
    _stub(repo, extra='\n[tool.seams.model.guess]\nmodel = "stub-2"\n')
    report = json.loads(_run(["score", "--format", "json", "--seed", "1"], capsys)[0])
    assert _pairs(report["models"]) == [("plan", "stub", "stub-1"), ("guess", "stub", "stub-2")]
    out, _ = _run(["score", "--seed", "1"], capsys)
    assert "Model stub/stub-1 (plan)" in out.splitlines() and "Model stub/stub-2 (guess)" in out.splitlines()


# Criterion 1. seams plan predictions and seams models test results carry the same names.


def test_plan_predictions_name_the_models_in_json_and_text(repo: Path, capsys) -> None:
    _stub(repo)
    report = json.loads(_run(["plan", "--json", "--seed", "1"], capsys)[0])
    assert report["prediction"] is not None and _pairs(report["models"]) == STUB_BOTH
    out, _ = _run(["plan", "--score", "--seed", "1"], capsys)
    assert [line for line in out.splitlines() if line.startswith("Model ")] == STUB_LINES


def test_models_test_names_the_guess_model_in_json_and_text(repo: Path, capsys) -> None:
    _stub(repo)
    result = json.loads(_run(["models", "test", "--format", "json"], capsys)[0])
    assert result["models"] == [{"provider": "stub", "name": "stub-1", "step": "guess"}]
    out, _ = _run(["models", "test"], capsys)
    assert "Model stub/stub-1 (guess)" in out.splitlines()


# Criterion 3. A result made with no model shows none.


def test_the_structure_facts_name_no_model(repo: Path, capsys) -> None:
    facts = json.loads(_run(["score", "--facts", "--json"], capsys)[0])
    assert facts["models"] == []
    out, _ = _run(["score", "--facts"], capsys)
    assert "Model none" in out.splitlines()


def test_a_score_with_no_model_found_shows_the_facts_with_model_none(repo: Path, capsys) -> None:
    out, _ = _run(["score"], capsys)
    assert "Model none" in out.splitlines()
    assert json.loads(_run(["score", "--format", "json"], capsys)[0])["models"] == []


def test_a_plan_with_no_model_shows_model_none(repo: Path, capsys) -> None:
    report = json.loads(_run(["plan", "--json"], capsys)[0])
    assert report["models"] == []
    out, _ = _run(["plan", "--force"], capsys)
    assert "Model none" in out.splitlines()


# Criterion 4. A score read back from an earlier run keeps the model that made it, not the one configured now.


def test_saved_questions_keep_the_model_that_wrote_them_after_the_config_changes(repo: Path, capsys) -> None:
    _stub(repo, "stub-1")
    _run(["plan", "--json", "--seed", "1"], capsys)
    saved = json.loads((repo / ".seams/questions.json").read_text())
    assert _pairs(saved["models"]) == [("plan", "stub", "stub-1")]
    _stub(repo, "stub-2")
    report = json.loads(_run(["plan", "--score", "--json", "--seed", "1"], capsys)[0])
    assert _pairs(report["models"]) == [("plan", "stub", "stub-1"), ("guess", "stub", "stub-2")]
    assert report["models"][0]["saved_in"] == ".seams/questions.json"


def test_questions_saved_before_models_were_recorded_show_model_unknown(repo: Path, capsys) -> None:
    _stub(repo)
    _run(["plan", "--json", "--seed", "1"], capsys)
    path = repo / ".seams/questions.json"
    saved = json.loads(path.read_text())
    del saved["models"]
    path.write_text(json.dumps(saved))
    out, _ = _run(["plan", "--score", "--seed", "1"], capsys)
    assert "Model unknown (plan)" in out.splitlines() and "Model stub/stub-1 (guess)" in out.splitlines()
    assert "Model stub/stub-1 (plan)" not in out


# Criterion 5. Only the provider and model name appear, never a key, a base URL or a file path.


def test_no_key_base_url_or_path_appears_in_any_score_output(repo: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("SEAMS_SENTINEL_KEY", SECRET_VALUE)
    model_path = str(Path.home() / "models" / "stub-1.gguf")
    _stub(repo, model_path, f'base_url = "{SECRET_URL}"\napi_key_env = "SEAMS_SENTINEL_KEY"\n')
    outputs = []
    for arguments in (["score", "--format", "json", "--seed", "1"], ["score", "--seed", "1"],
                      ["plan", "--json", "--seed", "1"], ["plan", "--score", "--seed", "1"],
                      ["models", "test", "--format", "json"], ["models", "test"]):
        outputs.extend(_run(arguments, capsys))
    outputs += [path.read_text() for path in (repo / ".seams").glob("*.json")]
    joined = "\n".join(outputs)
    assert "Model stub/stub-1.gguf (guess)" in joined
    for secret in (SECRET_VALUE, SECRET_URL, "sentinel-host", model_path, "/models/", "SEAMS_SENTINEL_KEY"):
        assert secret not in joined


@pytest.mark.parametrize(("given", "shown"), [
    ("gemma3:4b", "gemma3:4b"),
    ("hf.co/org/model:Q4_K_M", "hf.co/org/model:Q4_K_M"),
    ("/opt/models/q4.gguf", "q4.gguf"),
    ("~/models/q4.gguf", "q4.gguf"),
    ("C:\\Users\\me\\models\\q4.gguf", "q4.gguf"),
    ("http://10.0.0.5:8080/v1/llama", "llama"),
    ("command:/usr/bin/python3", "python3"),
    ("", "unknown"),
])
def test_a_name_that_is_a_path_or_url_keeps_only_its_last_part(given: str, shown: str) -> None:
    assert safe_name(given) == shown


def test_reading_back_never_falls_back_to_the_configured_model() -> None:
    assert read_back({"models": [{"step": "plan", "provider": "stub", "name": "stub-1"}]}, "plan")["name"] == "stub-1"
    assert read_back({}, "plan") == {"provider": "unknown", "name": "unknown", "step": "plan"}
    assert lines([read_back(None, "plan")]) == ["Model unknown (plan)"] and lines([]) == ["Model none"]


# The same names on a TypeScript repo, with no Python project file.


def test_a_typescript_score_names_stub_and_stub_1(tmp_path: Path, monkeypatch, capsys) -> None:
    _install_stub(monkeypatch)
    root = tmp_path / "ts"
    shutil.copytree(FIXTURES / "js_plan", root)
    monkeypatch.chdir(root)
    (root / "seams.toml").write_text('[model]\nprovider = "stub"\nmodel = "stub-1"\n')
    out, _ = _run(["score", "--format", "json", "--seed", "1"], capsys)
    assert _pairs(json.loads(out)["models"]) == STUB_BOTH
    out, _ = _run(["score", "--seed", "1"], capsys)
    assert [line for line in out.splitlines() if line.startswith("Model ")] == STUB_LINES
    page = (root / "seams-report.html").read_text()
    assert [line for line in STUB_LINES if line in page] == STUB_LINES
