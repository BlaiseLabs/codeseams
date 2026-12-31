"""Test command exit code behaviour."""

from codeseams.cli import run
from codeseams.exits import ExitCode


def test_unbuilt_command_returns_tool_error(monkeypatch, capsys) -> None:
    monkeypatch.setattr("codeseams.cli.load_settings", lambda: None)

    result = run(["score"])

    assert result is ExitCode.TOOL_ERROR
    assert "not built yet" in capsys.readouterr().out


def test_bad_settings_return_tool_error(monkeypatch, capsys) -> None:
    def bad_settings() -> None:
        raise __import__("codeseams.model_rules.settings", fromlist=["SettingsError"]).SettingsError("bad file")

    monkeypatch.setattr("codeseams.cli.load_settings", bad_settings)

    result = run(["score"])

    assert result is ExitCode.TOOL_ERROR
    assert "Settings error: bad file" in capsys.readouterr().err


def test_help_is_clean(capsys) -> None:
    result = run(["--help"])

    assert result is ExitCode.CLEAN
    assert "untangle" in capsys.readouterr().out
