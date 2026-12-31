"""Test provider plug-ins and preset aliases without a network connection."""

from __future__ import annotations

import ast
import runpy
from io import StringIO
from pathlib import Path

import pytest

from codeseams.exits import ExitCode
from codeseams.model_commands.models_cli import run_models_list
from codeseams.model_rules.settings import load_settings
from codeseams.models import ModelError, load, registry
from codeseams.models.api import PROVIDER_API_VERSION, SCHEMA_SUPPORT_VALUES, Usage


class Point:
    """Small stand-in for an installed entry point."""

    def __init__(self, name: str, factory: object = None, error: Exception | None = None) -> None:
        self.name, self.value, self.factory, self.error = name, f"fixture:{name}", factory, error

    def load(self) -> object:
        """Return a factory or reproduce an import failure."""
        if self.error:
            raise self.error
        return self.factory


class Stub:
    """A version-one provider with a fixed no-network reply."""

    SEAMS_PROVIDER_API = PROVIDER_API_VERSION
    schema_support = "none"
    context_tokens = 1

    def __init__(self, **_: object) -> None:
        self.name, self.last_usage = "stub", Usage()

    def complete(self, *_: object, **__: object) -> str:
        """Return the fixture reply."""
        return "stub reply"


def _points(monkeypatch: pytest.MonkeyPatch, *points: Point) -> None:
    monkeypatch.setattr(registry, "entry_points", lambda *, group: points if group == "seams.models" else [])


def test_plugin_lists_and_answers_without_a_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """An installed third-party entry point is listed and instantiated."""
    _points(monkeypatch, Point("sample", Stub))
    settings = load_settings(Path("/tmp/nonexistent-seams-settings"))
    stdout, stderr = StringIO(), StringIO()

    assert run_models_list(settings, False, stdout, stderr) is ExitCode.CLEAN
    assert "provider sample" in stdout.getvalue()
    assert load({"provider": "sample"}).complete([]) == "stub reply"


def test_legacy_openai_compatible_name_uses_the_builtin_entry_point(monkeypatch: pytest.MonkeyPatch) -> None:
    """The documented hyphenated spelling still resolves through the canonical entry point."""
    _points(monkeypatch, Point("openai_compatible", Stub))

    assert load({"provider": "openai-compatible"}).complete([]) == "stub reply"
    monkeypatch.setattr("codeseams.models.runtime.frozen", lambda: True)
    assert load({"provider": "openai-compatible"}).complete([]) == "stub reply"


def test_failed_duplicate_and_wrong_version_plugins_are_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    """Discovery continues past imports while unsafe provider names refuse a run."""
    class Old(Stub):
        SEAMS_PROVIDER_API = 2

    _points(monkeypatch, Point("broken", error=ImportError("missing fixture")), Point("old", Old))
    rows = registry.providers()
    assert [row.error for row in rows] == ["missing fixture", "targets interface 2, Seams provides 1"]
    with pytest.raises(ModelError, match=r"could not load model provider 'old'.*targets interface 2, Seams provides 1"):
        load({"provider": "old"})

    _points(monkeypatch, Point("same", Stub), Point("same", Stub))
    with pytest.raises(ModelError, match="Two model providers.*same"):
        load({"provider": "same"})


def test_project_preset_wins_and_routes_to_its_builtin_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A project preset expands into a normal built-in model configuration."""
    home = tmp_path / "home"
    (home / ".config/seams").mkdir(parents=True)
    (home / ".config/seams/providers.toml").write_text(
        '[providers.local]\ntype = "openai_compatible"\nbase_url = "http://user"\nmodel = "user"\napi_key_env = "USER_KEY"\n'
    )
    (tmp_path / "seams.toml").write_text(
        '[providers.local]\ntype = "openai_compatible"\nbase_url = "http://project"\nmodel = "project"\napi_key_env = "KEY"\n'
        '[model]\nprovider = "local"\n'
    )
    monkeypatch.setattr("codeseams.model_rules.settings.Path.home", lambda: home)

    settings = load_settings(tmp_path)

    assert settings.model_for() == {
        "provider": "openai_compatible", "base_url": "http://project", "model": "project", "api_key_env": "KEY",
    }


def test_sample_plugin_only_imports_the_public_interface() -> None:
    """The documented sample stays usable without importing Seams internals."""
    path = Path("docs/plugins/sample_provider/src/sample_provider/provider.py")
    imports = [node.module for node in ast.walk(ast.parse(path.read_text())) if isinstance(node, ast.ImportFrom)]

    assert imports == ["codeseams.models.api"]


def test_every_builtin_and_the_sample_plugin_declare_supported_output_and_context() -> None:
    """The provider contract includes declarations without starting a model or a network request."""
    sample_path = Path("docs/plugins/sample_provider/src/sample_provider/provider.py")
    sample = runpy.run_path(sample_path)["SampleProvider"]
    factories = [registry.provider(name).factory for name in registry.BUILT_IN_POINTS] + [sample]

    for factory in factories:
        assert factory.schema_support in SCHEMA_SUPPORT_VALUES
        assert isinstance(factory.context_tokens, int)
        assert not isinstance(factory.context_tokens, bool)
        assert factory.context_tokens > 0


@pytest.mark.parametrize(
    ("name", "factory", "declaration"),
    [
        ("missing-schema", type("MissingSchema", (), {"SEAMS_PROVIDER_API": 1, "context_tokens": 1}), "schema_support"),
        ("missing-context", type("MissingContext", (), {"SEAMS_PROVIDER_API": 1, "schema_support": "json"}), "context_tokens"),
        ("bad-schema", type("BadSchema", (), {"SEAMS_PROVIDER_API": 1, "schema_support": "text", "context_tokens": 1}),
         "schema_support"),
        ("bad-context", type("BadContext", (), {"SEAMS_PROVIDER_API": 1, "schema_support": "none", "context_tokens": 0}),
         "context_tokens"),
    ],
)
def test_provider_missing_or_invalid_declarations_fail_with_its_name(
    monkeypatch: pytest.MonkeyPatch, name: str, factory: type[object], declaration: str,
) -> None:
    """Plug-ins cannot load until both provider declarations are valid."""
    _points(monkeypatch, Point(name, factory))

    with pytest.raises(ModelError, match=rf"provider '{name}'.*{declaration}"):
        load({"provider": name})
