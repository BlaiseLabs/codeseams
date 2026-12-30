"""Check model plug-in discovery and the vendor-SDK boundary."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from codeseams import models
from codeseams.models import ModelError, load


def test_source_never_imports_a_model_vendor_sdk() -> None:
    """Keep the core HTTP-only even if an SDK becomes installed incidentally."""
    source = Path(__file__).parents[1] / "src" / "codeseams"
    forbidden = {"openai", "anthropic", "google", "ollama"}
    imports = [
        name
        for path in source.rglob("*.py")
        for name in _imports(path)
        if name.split(".", 1)[0] in forbidden
    ]

    assert imports == []


def test_vendor_sdk_check_rejects_python_and_js_core_imports(tmp_path: Path) -> None:
    """The CI command catches every supported literal import form."""
    python = tmp_path / "src" / "codeseams" / "bad.py"
    javascript = tmp_path / "npm" / "helper" / "bad.mjs"
    python.parent.mkdir(parents=True)
    javascript.parent.mkdir(parents=True)
    python.write_text(
        "import openai\nfrom google import genai\nimport importlib\n"
        "importlib.import_module('anthropic.client')\n__import__('langchain_openai')\n"
    )
    javascript.write_text(
        "import OpenAI from 'openai';\nconst sdk = require('@anthropic-ai/sdk/streaming');\n"
        "await import('@google/generative-ai');\nexport { sdk } from 'ollama';\n"
    )

    result = _vendor_check(tmp_path)

    assert result.returncode == 1
    assert "bad.py:1: forbidden vendor SDK import 'openai'" in result.stdout
    assert "bad.py:2: forbidden vendor SDK import 'google.genai'" in result.stdout
    assert "bad.mjs:3: forbidden vendor SDK import '@google/generative-ai'" in result.stdout
    assert "bad.mjs:4: forbidden vendor SDK import 'ollama'" in result.stdout


def test_vendor_sdk_check_rejects_aliased_and_multiline_imports(tmp_path: Path) -> None:
    """The check follows stdlib aliases and prettier-wrapped JS imports."""
    python = tmp_path / "src" / "codeseams" / "bad.py"
    javascript = tmp_path / "js" / "bad.mjs"
    python.parent.mkdir(parents=True)
    javascript.parent.mkdir(parents=True)
    python.write_text(
        "from importlib import import_module as im\n"
        "import importlib as il\n"
        "import builtins\n"
        "im('openai')\nil.import_module('anthropic')\n"
        "builtins.__import__('cohere')\nim(name='mistralai')\n"
    )
    javascript.write_text("import {\n  OpenAI,\n  AzureOpenAI,\n} from 'openai';\n")

    result = _vendor_check(tmp_path)

    assert result.returncode == 1
    assert "bad.py:4: forbidden vendor SDK import 'openai'" in result.stdout
    assert "bad.py:5: forbidden vendor SDK import 'anthropic'" in result.stdout
    assert "bad.py:6: forbidden vendor SDK import 'cohere'" in result.stdout
    assert "bad.py:7: forbidden vendor SDK import 'mistralai'" in result.stdout
    assert "bad.mjs:1: forbidden vendor SDK import 'openai'" in result.stdout


def test_vendor_sdk_check_passes_after_bad_import_is_removed(tmp_path: Path) -> None:
    """Removing a forbidden core import makes the same check pass."""
    path = tmp_path / "src" / "codeseams" / "clean.py"
    path.parent.mkdir(parents=True)
    path.write_text("import json\n")

    result = _vendor_check(tmp_path)

    assert result.returncode == 0
    assert result.stdout == ""


def test_vendor_sdk_check_does_not_scan_plugins(tmp_path: Path) -> None:
    """An external plug-in remains free to use an SDK."""
    plugin = tmp_path / "plugins" / "uses_sdk.py"
    plugin.parent.mkdir()
    plugin.write_text("import openai\n")

    result = _vendor_check(tmp_path)

    assert result.returncode == 0


def _vendor_check(root: Path) -> subprocess.CompletedProcess[str]:
    """Run the same command used by CI against an isolated source tree."""
    repository = Path(__file__).parents[1]
    return subprocess.run(
        [sys.executable, str(repository / "scripts/check_vendor_sdks.py"), "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )


def _imports(path: Path) -> list[str]:
    """Read all static import roots from one Python module."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names.append(node.module or "")
            names.extend(alias.name for alias in node.names)
    return names


def test_build_configuration_registers_every_builtin_provider() -> None:
    """Built-ins remain discoverable through the public seams.models group."""
    try:
        import tomllib
    except ModuleNotFoundError:  # pragma: no cover - Python 3.10 only
        import tomli as tomllib
    project = Path(__file__).parents[1] / "pyproject.toml"
    names = tomllib.loads(project.read_text(encoding="utf-8"))["project"]["entry-points"]["seams.models"]

    assert {"openai_compatible", "ollama", "anthropic", "gemini", "command", "recorded"} <= set(names)


def test_load_uses_a_third_party_entry_point(monkeypatch: pytest.MonkeyPatch) -> None:
    """A provider outside the built-in names is loaded through entry points."""
    class External:
        SEAMS_PROVIDER_API = 1
        schema_support = "none"
        context_tokens = 1

        def __init__(self, label: str) -> None:
            self.label = label

    class Point:
        name = "external"

        @staticmethod
        def load() -> type[External]:
            return External

    monkeypatch.setattr(models.registry, "entry_points", lambda *, group: [Point()] if group == "seams.models" else [])

    result = load({"provider": "external", "label": "from-plugin"})

    assert isinstance(result, External)
    assert result.label == "from-plugin"


def test_load_rejects_invalid_recording_configuration() -> None:
    """Nested recorder options must be a provider table."""
    with pytest.raises(ModelError, match="record_provider"):
        load({"provider": "recorded", "path": "answers.json", "record_provider": "command"})
