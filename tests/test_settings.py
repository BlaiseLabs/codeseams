"""Test project settings discovery and errors."""

from pathlib import Path

import pytest

from codeseams.model_rules.settings import DEFAULT_VALUES, SettingsError, load_settings


def test_loads_defaults_when_no_settings_file_exists(tmp_path: Path) -> None:
    settings = load_settings(tmp_path)

    assert dict(settings.values) == DEFAULT_VALUES
    assert settings.source is None


def test_pyproject_settings_take_precedence_over_seams_toml(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.seams]\ninclude_tests = true\n")
    (tmp_path / "seams.toml").write_text("max_module_lines = 20\n")

    settings = load_settings(tmp_path)

    assert settings.get("include_tests") is True
    assert settings.get("max_module_lines") == DEFAULT_VALUES["max_module_lines"]
    assert settings.source == tmp_path / "pyproject.toml"


def test_uses_seams_toml_when_pyproject_has_no_seams_table(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'example'\n")
    (tmp_path / "seams.toml").write_text("max_module_lines = 20\n")

    settings = load_settings(tmp_path)

    assert settings.get("max_module_lines") == 20
    assert settings.source == tmp_path / "seams.toml"


def test_bad_settings_file_has_plain_error(tmp_path: Path) -> None:
    (tmp_path / "seams.toml").write_text("not valid = [\n")

    with pytest.raises(SettingsError, match="Could not read settings file"):
        load_settings(tmp_path)


def test_model_plan_and_guess_inherit_base_configuration(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """
[tool.seams.model]
provider = "command"
argv = ["model"]
timeout = 12

[tool.seams.model.plan]
timeout = 30

[tool.seams.model.guess]
argv = ["guesser"]
"""
    )

    settings = load_settings(tmp_path)

    assert settings.model_for() == {"provider": "command", "argv": ["model"], "timeout": 12}
    assert settings.model_for("plan") == {"provider": "command", "argv": ["model"], "timeout": 30}
    assert settings.model_for("guess") == {"provider": "command", "argv": ["guesser"], "timeout": 12}


@pytest.mark.parametrize(
    "setting",
    [
        'api_key = "not-allowed"',
        'base_url = "sk-abcdefgh"',
        'base_url = "ghp_abcdefgh"',
        'base_url = "xai-abcdefgh"',
        'base_url = "AIzaabcdefgh"',
        'api_key_env = "not-an-environment-name"',
    ],
)
def test_model_settings_refuse_key_values_and_bad_environment_names(tmp_path: Path, setting: str) -> None:
    (tmp_path / "pyproject.toml").write_text(f"[tool.seams.model]\nprovider = 'command'\n{setting}\n")

    with pytest.raises(SettingsError):
        load_settings(tmp_path)


@pytest.mark.parametrize("environment_name", ["API_KEY_FOR_OPENAI", "MY_API_KEY_12345678"])
def test_model_settings_accept_environment_names_that_look_like_key_names(
    tmp_path: Path, environment_name: str,
) -> None:
    """Environment variable names are references, not direct credentials."""
    (tmp_path / "pyproject.toml").write_text(
        f"[tool.seams.model]\nprovider = 'anthropic'\nmodel = 'm'\napi_key_env = '{environment_name}'\n"
    )

    settings = load_settings(tmp_path)

    assert settings.model_for()["api_key_env"] == environment_name


def test_provider_change_cannot_inherit_endpoint_or_key_name(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """
[tool.seams.model]
provider = "openai_compatible"
base_url = "http://127.0.0.1"
model = "m"
api_key_env = "MODEL_KEY"

[tool.seams.model.plan]
provider = "anthropic"
model = "claude-haiku-5-5"
"""
    )

    with pytest.raises(SettingsError, match="must set api_key_env, base_url"):
        load_settings(tmp_path).model_for("plan")


def test_provider_change_drops_the_endpoint_keys_its_provider_does_not_take(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """
[tool.seams.model]
provider = "openai_compatible"
base_url = "http://127.0.0.1"
model = "m"
api_key_env = "MODEL_KEY"

[tool.seams.model.plan]
provider = "command"
argv = ["planner"]

[tool.seams.model.guess]
provider = "ollama"
base_url = "http://127.0.0.1:11434"
"""
    )

    settings = load_settings(tmp_path)
    assert settings.model_for("plan") == {"provider": "command", "argv": ["planner"]}
    assert settings.model_for("guess") == {"provider": "ollama", "base_url": "http://127.0.0.1:11434", "model": "m"}


def test_recording_provider_also_refuses_a_nested_key_value(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """
[tool.seams.model]
provider = "recorded"
path = "answers.json"

[tool.seams.model.record_provider]
provider = "openai_compatible"
api_key = "not-allowed"
"""
    )

    with pytest.raises(SettingsError, match=r"\[tool.seams.model.record_provider\] api_key would hold"):
        load_settings(tmp_path)

