"""Keys stay in the environment. Settings files name a variable in api_key_env and never hold the key."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from model_servers import fake_server

from codeseams import models
from codeseams.cli import run
from codeseams.model_rules.settings import load_settings

CANARY = "sk-TEST-CANARY-0001-abcdefgh"
GUESS = [{"role": "user", "content": "Pick a file.\nFILES\n1 app.py\nQUESTION\nWhere is hello?"}]
CLOUD = 'provider = "openai_compatible"\nbase_url = "http://127.0.0.1:9/v1"\nmodel = "m"\n'


def _seams(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
           arguments: list[str] | None = None) -> tuple[int, str]:
    """Run one Seams command in *repo* and return its exit code and everything it printed."""
    monkeypatch.chdir(repo)
    monkeypatch.setattr("codeseams.model_rules.settings.Path.home", lambda: repo / "home")
    errors = io.StringIO()
    code = run(arguments or ["score", "--facts"], stderr=errors)
    printed = capsys.readouterr()
    return code, printed.out + printed.err + errors.getvalue()


def _project(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text('"""A tiny app."""\n\n\ndef hello():\n    return 1\n')
    return repo


# Every model table in pyproject.toml and seams.toml, criterion 1, failing with exit 2, criterion 2.
TABLES = {
    "base": ("[{p}model]\n" + CLOUD + "{bad}\n", "[{p}model]"),
    "plan": ("[{p}model]\n" + CLOUD + "\n[{p}model.plan]\n{bad}\n", "[{p}model.plan]"),
    "guess": ("[{p}model]\n" + CLOUD + "\n[{p}model.guess]\n{bad}\n", "[{p}model.guess]"),
    "recording": ('[{p}model]\nprovider = "recorded"\npath = "a.json"\n\n[{p}model.record_provider]\n' + CLOUD
                  + "{bad}\n", "[{p}model.record_provider]"),
    "guess recording": ("[{p}model]\n" + CLOUD + '\n[{p}model.guess]\nprovider = "recorded"\npath = "a.json"\n\n'
                        "[{p}model.guess.record_provider]\n" + CLOUD + "{bad}\n",
                        "[{p}model.guess.record_provider]"),
    "preset": ('[{p}providers.cloud]\ntype = "openai_compatible"\nbase_url = "http://x"\nmodel = "m"\n{bad}\n',
               "[{p}providers.cloud]"),
}
FILES = {"pyproject.toml": "tool.seams.", "seams.toml": ""}
BAD = {
    "api_key": f'api_key = "{CANARY}"',
    "key": f'key = "{CANARY}"',
    "token": f'token = "{CANARY}"',
    "Token": f'Token = "{CANARY}"',
    "api_key_env": f'api_key_env = "{CANARY}"',
}


@pytest.mark.parametrize("field", sorted(BAD))
@pytest.mark.parametrize("table", sorted(TABLES))
@pytest.mark.parametrize("file_name", sorted(FILES))
def test_a_key_in_any_model_table_stops_loading_with_exit_2_naming_file_table_and_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    file_name: str, table: str, field: str,
) -> None:
    repo = _project(tmp_path)
    text, name = TABLES[table]
    prefix = FILES[file_name]
    (repo / file_name).write_text(text.format(p=prefix, bad=BAD[field]))
    code, printed = _seams(repo, monkeypatch, capsys)
    assert code == 2
    assert str(repo / file_name) in printed and name.format(p=prefix) in printed
    assert f"{field} " in printed and "ANTHROPIC_API_KEY" in printed and "api_key_env" in printed
    assert "CANARY" not in printed and "abcdefgh" not in printed and "Traceback" not in printed


@pytest.mark.parametrize("value", ["my_key", "1KEY", "MY-KEY", "MY KEY", "", "Ab"])
def test_an_api_key_env_that_is_not_a_variable_name_fails_with_exit_2_and_hides_the_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], value: str,
) -> None:
    repo = _project(tmp_path)
    (repo / "seams.toml").write_text(f'[model]\n{CLOUD}api_key_env = "{value}"\n')
    code, printed = _seams(repo, monkeypatch, capsys)
    assert code == 2 and "[model] api_key_env" in printed and "ANTHROPIC_API_KEY" in printed
    assert "Put the variable name there" in printed
    if value:
        assert f'"{value}"' not in printed


def test_a_number_in_api_key_env_is_refused_too(tmp_path, monkeypatch, capsys) -> None:
    repo = _project(tmp_path)
    (repo / "seams.toml").write_text(f"[model]\n{CLOUD}api_key_env = 12345678\n")
    code, printed = _seams(repo, monkeypatch, capsys)
    assert code == 2 and "api_key_env" in printed and "12345678" not in printed


def test_a_key_in_a_seams_toml_that_pyproject_overrides_is_still_refused(tmp_path, monkeypatch, capsys) -> None:
    repo = _project(tmp_path)
    (repo / "pyproject.toml").write_text("[tool.seams]\nmax_file_lines = 900\n")
    (repo / "seams.toml").write_text(f'[model]\n{CLOUD}api_key = "{CANARY}"\n')
    code, printed = _seams(repo, monkeypatch, capsys)
    assert code == 2 and str(repo / "seams.toml") in printed and "CANARY" not in printed


def test_a_key_in_the_user_providers_file_is_refused_naming_that_file(tmp_path, monkeypatch, capsys) -> None:
    repo = _project(tmp_path)
    user_file = repo / "home" / ".config" / "seams" / "providers.toml"
    user_file.parent.mkdir(parents=True)
    user_file.write_text(f'[providers.mine]\ntype = "anthropic"\nmodel = "m"\ntoken = "{CANARY}"\n')
    code, printed = _seams(repo, monkeypatch, capsys)
    assert code == 2 and str(user_file) in printed and "[providers.mine] token" in printed
    assert "CANARY" not in printed


def test_seams_undo_is_never_blocked_by_a_key_in_settings(tmp_path, monkeypatch, capsys) -> None:
    repo = _project(tmp_path)
    (repo / "seams.toml").write_text(f'[model]\n{CLOUD}api_key = "{CANARY}"\n')
    _, printed = _seams(repo, monkeypatch, capsys, ["undo"])
    assert "Settings error" not in printed and "CANARY" not in printed


# The key is read from the environment at call time, criterion 4.


def test_loading_never_reads_the_variable_and_the_call_reads_it(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("MY_KEY", raising=False)
    with fake_server("lmstudio", ["m"]) as server:
        (tmp_path / "seams.toml").write_text(
            f'[model]\nprovider = "openai_compatible"\nbase_url = "{server.url}/v1"\nmodel = "m"\n'
            'api_key_env = "MY_KEY"\n'
        )
        settings = load_settings(tmp_path)
        model = models.load(dict(settings.model_for("guess")))
        monkeypatch.setenv("MY_KEY", "stub-value-one")
        model.complete(GUESS)
        monkeypatch.setenv("MY_KEY", "stub-value-two")
        model.complete(GUESS)
    assert server.authorizations == ["Bearer stub-value-one", "Bearer stub-value-two"]


def _cloud_repo(tmp_path: Path, url: str) -> Path:
    repo = _project(tmp_path)
    (repo / "pyproject.toml").write_text(
        f'[tool.seams.model]\nprovider = "openai_compatible"\nbase_url = "{url}/v1"\nmodel = "m"\n'
        'api_key_env = "MY_KEY"\n'
    )
    return repo


def test_with_my_key_set_the_model_test_runs_and_sends_the_key(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("MY_KEY", "stub-value")
    with fake_server("lmstudio", ["m"]) as server:
        code, printed = _seams(_cloud_repo(tmp_path, server.url), monkeypatch, capsys, ["models", "test"])
    assert code in (0, 1), printed
    assert server.authorizations and set(server.authorizations) == {"Bearer stub-value"}
    assert "stub-value" not in printed


@pytest.mark.parametrize("arguments", [["models", "test"], ["score"], ["plan"]])
def test_with_my_key_unset_the_first_call_stops_with_exit_2_naming_it(
    tmp_path, monkeypatch, capsys, arguments: list[str],
) -> None:
    monkeypatch.delenv("MY_KEY", raising=False)
    with fake_server("lmstudio", ["m"]) as server:
        code, printed = _seams(_cloud_repo(tmp_path, server.url), monkeypatch, capsys, arguments)
    assert code == 2 and "MY_KEY" in printed and "Traceback" not in printed
    assert server.seen == []


# A model table with no key field loads, criterion 5.


@pytest.mark.parametrize("table", [
    '[model]\nprovider = "ollama"\nmodel = "gemma3:4b"\n',
    '[model]\nprovider = "ollama"\nbase_url = "http://127.0.0.1:11434"\nmodel = "gemma3:4b"\nnum_ctx = 8192\n',
    '[model]\nprovider = "command"\nargv = ["my-model", "--json"]\n',
    '[model]\nprovider = "openai_compatible"\nbase_url = "http://127.0.0.1:1234/v1"\nmodel = "qwen3-4b"\n',
])
def test_a_model_table_with_no_key_field_loads(tmp_path, monkeypatch, capsys, table: str) -> None:
    repo = _project(tmp_path)
    (repo / "seams.toml").write_text(table)
    code, printed = _seams(repo, monkeypatch, capsys)
    assert code == 0 and "Settings error" not in printed
    assert "api_key_env" not in load_settings(repo).model_for("guess")


def test_packages_with_my_key_unset_stops_with_exit_2_naming_it(tmp_path, monkeypatch, capsys) -> None:
    """The one model call of seams packages, the use line of a module with no docstring, stops on a missing key."""
    from test_packages import SHOP, _write

    monkeypatch.delenv("MY_KEY", raising=False)
    with fake_server("lmstudio", ["m"]) as server:
        _write(tmp_path, {**SHOP, "pyproject.toml": (
            f"[project]\nname = 'shop'\n\n[tool.seams.model]\nprovider = 'openai_compatible'\n"
            f"base_url = '{server.url}/v1'\nmodel = 'm'\napi_key_env = 'MY_KEY'\n")})
        code, printed = _seams(tmp_path, monkeypatch, capsys, ["packages"])
    assert code == 2 and "MY_KEY" in printed and "Traceback" not in printed
    assert server.seen == []


def test_a_javascript_repo_gets_the_same_refusal_and_node_never_starts(tmp_path, monkeypatch, capsys) -> None:
    repo = tmp_path / "web"
    repo.mkdir()
    (repo / "package.json").write_text('{"name": "web"}\n')
    (repo / "index.js").write_text("export function hello() {\n  return 1;\n}\n")
    (repo / "seams.toml").write_text(f'[model]\nprovider = "anthropic"\nmodel = "m"\napi_key = "{CANARY}"\n')
    started: list[str] = []
    monkeypatch.setattr("codeseams.js_files.js_helper.find_node", lambda: started.append("node") or "node")
    code, printed = _seams(repo, monkeypatch, capsys)
    assert code == 2 and "[model] api_key" in printed and "CANARY" not in printed
    assert started == []
