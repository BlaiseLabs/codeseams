"""Test that planning-side calls and guessing calls each use their own model, and that bad model tables stop early."""

from __future__ import annotations

import ast
import json
import shutil
from pathlib import Path

import pytest
from model_servers import FIXTURES, fake, fake_server
from test_first_run import dead, scored_repo, use_servers

import codeseams.cli
import codeseams.model_commands.models_cli
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import NodeMissing, find_node
from codeseams.model_commands.local_model import LocalModel
from codeseams.model_rules.settings import SettingsError, load_settings

TWO_MODELS = ('[tool.seams.model]\nprovider = "command"\nargv = ["model-a"]\n\n'
              '[tool.seams.model.guess]\nargv = ["model-b"]\n')


def kind(prompt: str) -> str:
    """Name the job a prompt asks for, from the words each Seams prompt starts with."""
    if prompt.startswith("Write ") and "\nDEFINITIONS\n" in prompt:
        return "write questions"
    if prompt.startswith("Name and describe these fixed modules"):
        return "name modules"
    if prompt.startswith("These module names are vague"):
        return "rename modules"
    if "\nFILES\n" in prompt and "\nQUESTION\n" in prompt:
        return "guess"
    raise AssertionError(f"a prompt no test knows: {prompt[:60]}")


class Logged:
    """A stub provider that logs which model table served each call and answers like the fake command model."""

    def __init__(self, config: dict, log: list[tuple[str, str]]) -> None:
        self.label = config.get("model") or config["argv"][0]
        self.name, self.log = f"stub:{self.label}", log

    def complete(self, messages: list[dict[str, str]], **_: object) -> str:
        prompt = messages[-1]["content"]
        job = kind(prompt)
        self.log.append((self.label, job))
        if job == "write questions":
            return fake.plan_answer(prompt, 1000000)
        if job == "guess":
            return fake.guess_answer(prompt)
        if job == "name modules":
            count = len(ast.literal_eval(prompt.partition("\n")[2]))
            return json.dumps({"modules": [{"name": f"shop_part_{index}", "purpose": f"Holds shop part {index}."}
                                           for index in range(count)]})
        return json.dumps({"names": {}})


@pytest.fixture
def log(monkeypatch) -> list[tuple[str, str]]:
    """Build every model through the stub, which logs each call by the model table that served it."""
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(codeseams.cli, "load_model", lambda config: Logged(config, calls))
    monkeypatch.setattr(codeseams.model_commands.models_cli, "load_model", lambda config: Logged(config, calls))
    return calls


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    """The Python shop fixture with no settings, as the working folder."""
    root = scored_repo(tmp_path / "repo")
    monkeypatch.chdir(root)
    return root


def _json(arguments: list[str], capsys) -> dict:
    assert run(arguments) is ExitCode.CLEAN, capsys.readouterr().err
    return json.loads(capsys.readouterr().out)


def _groups(log: list[tuple[str, str]]) -> dict[str, set[str]]:
    """Map each model to the jobs it did."""
    found: dict[str, set[str]] = {}
    for label, job in log:
        found.setdefault(label, set()).add(job)
    return found


# Criteria 1 and 4. Planning, naming and question writing carry model A. Guessing and seams models test carry B.


def test_score_writes_questions_with_the_plan_model_and_guesses_with_the_guess_model(repo, log, capsys) -> None:
    (repo / "pyproject.toml").write_text(TWO_MODELS)
    report = _json(["score", "--format", "json", "--seed", "1"], capsys)
    assert _groups(log) == {"model-a": {"write questions"}, "model-b": {"guess"}}
    models = {entry["step"]: entry for entry in report["models"]}
    assert (models["plan"]["provider"], models["plan"]["name"]) == ("command", "model-a")
    assert (models["guess"]["provider"], models["guess"]["name"]) == ("command", "model-b")
    assert models["plan"]["usage"]["calls"] == sum(label == "model-a" for label, _ in log)
    assert models["guess"]["usage"]["calls"] == sum(label == "model-b" for label, _ in log)
    assert report["usage"]["calls"] == len(log)


def test_plan_names_and_writes_with_the_plan_model_and_predicts_with_the_guess_model(repo, log, capsys) -> None:
    (repo / "pyproject.toml").write_text(TWO_MODELS)
    report = _json(["plan", "--json", "--seed", "1"], capsys)
    jobs = _groups(log)
    assert set(jobs) == {"model-a", "model-b"}
    assert {"name modules", "write questions"} <= jobs["model-a"] and "guess" not in jobs["model-a"]
    assert jobs["model-b"] == {"guess"}
    assert report["prediction"] is not None
    assert [(entry["step"], entry["name"]) for entry in report["models"]] == [("plan", "model-a"),
                                                                               ("guess", "model-b")]
    # A hand-edited plan's score reuses the saved questions, so only the guess model is called. The plan model that
    # wrote those questions is still named, as the saved file recorded it.
    log.clear()
    report = _json(["plan", "--score", "--json", "--seed", "1"], capsys)
    assert _groups(log) == {"model-b": {"guess"}}
    assert [(entry["step"], entry["name"]) for entry in report["models"]] == [("plan", "model-a"),
                                                                               ("guess", "model-b")]
    assert report["models"][0]["saved_in"] == ".seams/questions.json" and "usage" not in report["models"][0]


def test_models_test_guesses_with_the_guess_model_only(repo, log, capsys) -> None:
    (repo / "pyproject.toml").write_text(TWO_MODELS)
    report = _json(["models", "test", "--format", "json"], capsys)
    assert _groups(log) == {"model-b": {"guess"}}
    assert report["models"] == [{"provider": "command", "name": "model-b", "step": "guess"}]


@pytest.fixture
def node() -> str:
    try:
        return find_node()
    except NodeMissing:
        pytest.skip("Node is not installed here.")


def test_a_typescript_repo_splits_the_groups_through_seams_toml(tmp_path, monkeypatch, node, log, capsys) -> None:
    root = tmp_path / "shop"
    shutil.copytree(FIXTURES / "js_plan", root)
    (root / "seams.toml").write_text('[model]\nprovider = "command"\nargv = ["model-a"]\n\n'
                                     '[model.plan]\ntimeout = 60\n\n[model.guess]\nargv = ["model-b"]\n')
    monkeypatch.chdir(root)
    report = _json(["plan", "--json"], capsys)
    jobs = _groups(log)
    assert "name modules" in jobs["model-a"] and "guess" not in jobs["model-a"]
    assert jobs.get("model-b", {"guess"}) == {"guess"}
    assert report["models"][0] == {**report["models"][0], "step": "plan", "name": "model-a"}


# Criterion 2. A missing group table uses the base table, a group table inherits what it leaves out, and with
# nothing set both groups use the model the local search finds.


@pytest.mark.parametrize(("tables", "plan", "guess"), [
    ('[tool.seams.model.plan]\nargv = ["planner"]\n', ["planner"], ["base"]),
    ('[tool.seams.model.guess]\nargv = ["guesser"]\n', ["base"], ["guesser"]),
    ("", ["base"], ["base"]),
])
def test_a_missing_group_table_uses_the_base_table(tmp_path, tables, plan, guess) -> None:
    (tmp_path / "pyproject.toml").write_text(f'[tool.seams.model]\nprovider = "command"\nargv = ["base"]\n{tables}')
    settings = load_settings(tmp_path)
    assert settings.model_for("plan") == {"provider": "command", "argv": plan}
    assert settings.model_for("guess") == {"provider": "command", "argv": guess}


def test_a_group_table_that_sets_only_the_model_inherits_the_provider_and_address(tmp_path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.seams.model]\nprovider = "ollama"\nbase_url = "http://127.0.0.1:11434"\nmodel = "gemma3:12b"\n'
        'timeout = 90\n\n[tool.seams.model.guess]\nmodel = "gemma3:4b"\n')
    settings = load_settings(tmp_path)
    assert settings.model_for("guess") == {"provider": "ollama", "base_url": "http://127.0.0.1:11434",
                                           "model": "gemma3:4b", "timeout": 90}
    assert settings.model_for("plan")["model"] == "gemma3:12b"


def test_with_nothing_set_both_groups_use_the_model_the_local_search_found(repo, log, monkeypatch, capsys) -> None:
    found = LocalModel({"provider": "ollama", "base_url": "http://127.0.0.1:11434", "model": "gemma3:4b"},
                       "Ollama at localhost:11434 with the model gemma3:4b")
    monkeypatch.setattr(codeseams.cli, "find_local_model", lambda: found)
    report = _json(["plan", "--json", "--seed", "1"], capsys)
    assert {label for label, _ in log} == {"gemma3:4b"}
    assert {"name modules", "write questions", "guess"} <= {job for _, job in log}
    assert [(entry["step"], entry["provider"], entry["name"]) for entry in report["models"]] == [
        ("plan", "ollama", "gemma3:4b"), ("guess", "ollama", "gemma3:4b")]


def test_with_nothing_set_and_nothing_found_plan_still_writes_unnamed_modules(repo, log, monkeypatch, capsys) -> None:
    monkeypatch.setattr(codeseams.cli, "find_local_model", lambda: None)
    report = _json(["plan", "--json"], capsys)
    assert log == [] and report["models"] == [] and report["usage"]["calls"] == 0
    assert all(module["name"].startswith("unnamed_") for module in report["modules"])


# Criterion 3. seams.toml spells the tables [model], [model.plan] and [model.guess]. Two files with a model stop.


def test_seams_toml_spells_the_three_tables_without_the_tool_prefix(tmp_path) -> None:
    (tmp_path / "seams.toml").write_text('[model]\nprovider = "command"\nargv = ["base"]\n\n'
                                         '[model.plan]\nargv = ["planner"]\n\n[model.guess]\ntimeout = 5\n')
    settings = load_settings(tmp_path)
    assert settings.model_for("plan") == {"provider": "command", "argv": ["planner"]}
    assert settings.model_for("guess") == {"provider": "command", "argv": ["base"], "timeout": 5}


@pytest.mark.parametrize(("pyproject", "standalone"), [
    (TWO_MODELS, '[model]\nprovider = "command"\nargv = ["other"]\n'),
    ('[tool.seams.model.guess]\nprovider = "command"\nargv = ["g"]\n', ('[model.plan]\nprovider = "command"\n'
                                                                       'argv = ["p"]\n')),
])
@pytest.mark.parametrize("command", [["score"], ["plan"], ["models", "test"], ["plan", "--check"]])
def test_a_model_in_both_files_stops_with_exit_2_naming_both(repo, log, capsys, pyproject, standalone,
                                                              command) -> None:
    (repo / "pyproject.toml").write_text(pyproject)
    (repo / "seams.toml").write_text(standalone)
    assert run(command) is ExitCode.TOOL_ERROR
    err = capsys.readouterr().err
    assert str(repo / "pyproject.toml") in err and str(repo / "seams.toml") in err
    assert log == []


def test_seams_toml_settings_without_a_model_beside_a_pyproject_model_are_not_a_conflict(tmp_path) -> None:
    (tmp_path / "pyproject.toml").write_text(TWO_MODELS)
    (tmp_path / "seams.toml").write_text("max_module_lines = 20\n")
    assert load_settings(tmp_path).model_for("guess")["argv"] == ["model-b"]


# Criterion 5. With a cloud plan model and a local guess model, no guessing prompt reaches the cloud endpoint, and the
# summary names the model that served each group.


def test_no_guessing_prompt_reaches_the_cloud_plan_model(repo, monkeypatch, capsys) -> None:
    monkeypatch.setenv("SEAMS_TEST_CLOUD_KEY", "test-value")
    use_servers(monkeypatch, dead(), dead())
    with fake_server("lmstudio", ["cloud-large"]) as cloud, fake_server("ollama", ["gemma3:4b"]) as local:
        (repo / "pyproject.toml").write_text(
            f'[tool.seams.model]\nprovider = "openai_compatible"\nbase_url = "{cloud.url}/v1"\n'
            f'model = "cloud-large"\napi_key_env = "SEAMS_TEST_CLOUD_KEY"\n\n'
            f'[tool.seams.model.guess]\nprovider = "ollama"\nbase_url = "{local.url}"\nmodel = "gemma3:4b"\n')
        assert run(["score", "--seed", "1"]) is ExitCode.CLEAN
    out = capsys.readouterr().out
    assert cloud.prompts and {kind(prompt) for prompt in cloud.prompts} == {"write questions"}
    assert local.prompts and {kind(prompt) for prompt in local.prompts} == {"guess"}
    plan_line = f"The plan model served {len(cloud.prompts)} model calls,"
    guess_line = f"The guess model served {len(local.prompts)} model calls,"
    assert any(line.startswith(plan_line) for line in out.splitlines()), out
    assert any(line.startswith(guess_line) for line in out.splitlines()), out
    assert "Model openai_compatible/cloud-large (plan)" in out.splitlines()
    assert "Model ollama/gemma3:4b (guess)" in out.splitlines()


def test_a_local_base_with_a_cloud_plan_table_must_name_the_cloud_address(tmp_path) -> None:
    """A group that changes provider never sends code to the base table's address by inheritance."""
    (tmp_path / "pyproject.toml").write_text(
        '[tool.seams.model]\nprovider = "ollama"\nbase_url = "http://127.0.0.1:11434"\nmodel = "gemma3:4b"\n\n'
        '[tool.seams.model.plan]\nprovider = "anthropic"\nmodel = "claude-haiku-5-5"\n')
    with pytest.raises(SettingsError, match=r"\[tool\.seams\.model\.plan\] changes provider and must set base_url"):
        load_settings(tmp_path)


# Criterion 6. An unknown key, a wrong type or an uninstalled provider stops every command with exit 2, naming the
# table and key, before any model call or local search.


@pytest.mark.parametrize(("file_name", "text", "expected"), [
    ("pyproject.toml", TWO_MODELS + 'modle = "x"\n', '[tool.seams.model.guess] modle is not a setting'),
    ("pyproject.toml", TWO_MODELS + '\n[tool.seams.model.plann]\nargv = ["x"]\n', "[tool.seams.model] plann is not"),
    ("pyproject.toml", TWO_MODELS.replace('argv = ["model-a"]', 'argv = ["model-a"]\ntimeout = "slow"'),
     "[tool.seams.model] timeout must be a number of seconds above 0"),
    ("pyproject.toml", TWO_MODELS + '\n[tool.seams.model.plan]\nprovider = "nowhere"\n',
     "[tool.seams.model.plan] provider 'nowhere' is not installed"),
    ("seams.toml", '[model]\nprovider = "command"\nargv = ["a"]\n\n[model.guess]\nargv = "b"\n',
     "[model.guess] argv must be a list of strings"),
    ("seams.toml", '[model]\nprovider = "ollama"\n', "[model] model is missing"),
    ("seams.toml", '[model.plan]\nprovider = "command"\nargv = ["a"]\n', "[model] provider is missing"),
])
@pytest.mark.parametrize("command", [["score"], ["plan"], ["plan", "--score"], ["models", "test"], ["apply"]])
def test_a_bad_model_table_stops_every_command_before_any_call(repo, log, monkeypatch, capsys, file_name, text,
                                                               expected, command) -> None:
    def no_search() -> None:
        raise AssertionError("the local search ran")

    monkeypatch.setattr(codeseams.cli, "find_local_model", no_search)
    monkeypatch.setattr(codeseams.model_commands.models_cli, "find_local_model", no_search)
    (repo / file_name).write_text(text)
    assert run(command) is ExitCode.TOOL_ERROR
    err = capsys.readouterr().err
    assert err.startswith("Settings error: ") and expected in err and "Traceback" not in err
    assert log == []


def test_the_provider_check_loads_no_provider_code(tmp_path, monkeypatch) -> None:
    """Only plugin names are read, so a vendor's package is never imported to check a table."""
    from importlib.metadata import EntryPoint

    def refuse(*_: object) -> None:
        raise AssertionError("a provider was loaded")

    monkeypatch.setattr(EntryPoint, "load", refuse)
    (tmp_path / "seams.toml").write_text('[model]\nprovider = "acme_models"\nmodel = "big"\n')
    with pytest.raises(SettingsError, match="'acme_models' is not installed"):
        load_settings(tmp_path)
