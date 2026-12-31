"""A model set once in the developer's own file is used where a project sets none."""

from __future__ import annotations

from pathlib import Path

import pytest

from codeseams.model_rules.settings import SettingsError, load_settings


@pytest.fixture
def own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    path = tmp_path / "config" / "seams" / "seams.toml"
    path.parent.mkdir(parents=True)
    path.write_text("[model]\nprovider = 'ollama'\nmodel = 'mine'\n")
    (tmp_path / "project").mkdir()
    return tmp_path / "project"


def test_the_own_model_fills_in_and_the_project_wins(own: Path) -> None:
    assert load_settings(own).get("model")["model"] == "mine"
    (own / "seams.toml").write_text("max_file_lines = 5\n")
    assert (load_settings(own).get("model")["model"], load_settings(own).get("max_file_lines")) == ("mine", 5)
    (own / "seams.toml").write_text("[model]\nprovider = 'ollama'\nmodel = 'theirs'\n")
    assert load_settings(own).get("model")["model"] == "theirs"


def test_the_own_file_holds_models_only(own: Path) -> None:
    (own.parent / "config" / "seams" / "seams.toml").write_text("[proof]\ntest_command = 'x'\n")
    with pytest.raises(SettingsError, match="only the"):
        load_settings(own)
