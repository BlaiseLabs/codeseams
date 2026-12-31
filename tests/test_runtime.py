"""Test how Seams finds the language runtimes it may use, in the Python install and in the npm build."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from codeseams.applying.apply_cli import missing_runtime
from codeseams.model_rules import runtime
from codeseams.model_rules.settings import Settings
from codeseams.models import ModelError, load
from codeseams.proving.proof import proof_settings


@pytest.fixture
def npm_build(monkeypatch, tmp_path):
    """Act as the npm build on a machine with no Python on the PATH."""
    monkeypatch.setattr(runtime, "frozen", lambda: True)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.delenv("SEAMS_PYTHON", raising=False)
    monkeypatch.setattr(runtime, "_warned", set())


def test_the_python_install_uses_its_own_python_and_keeps_every_file(tmp_path) -> None:
    files = [tmp_path / "a.py", tmp_path / "b.ts"]
    assert runtime.find_python() == runtime.sys.executable
    assert runtime.readable(files) == files


def test_the_npm_build_with_no_python_leaves_out_python_files_once(npm_build, tmp_path) -> None:
    warnings = []
    files = [tmp_path / "a.py", tmp_path / "b.py", tmp_path / "c.ts"]
    assert runtime.readable(files, warnings.append) == [tmp_path / "c.ts"]
    assert runtime.readable(files, warnings.append) == [tmp_path / "c.ts"]
    assert warnings == [f"Left out 2 Python files. {runtime.PYTHON_HINT}"]
    with pytest.raises(runtime.PythonMissing, match="Python 3.10 or later"):
        runtime.find_python()


@pytest.mark.skipif(os.name == "nt", reason="The stand-in Python is a shell script.")
def test_the_npm_build_finds_python_on_the_path_or_in_seams_python(npm_build, monkeypatch, tmp_path) -> None:
    folder = tmp_path / "bin"
    folder.mkdir()
    python = folder / "python3"
    python.write_text("#!/bin/sh\nexit 0\n")
    python.chmod(0o755)
    monkeypatch.setenv("PATH", str(folder))
    assert runtime.find_python() == str(python)
    assert runtime.readable([tmp_path / "a.py"]) == [tmp_path / "a.py"]
    monkeypatch.setenv("SEAMS_PYTHON", "/opt/python")
    assert runtime.find_python() == "/opt/python"


def test_a_js_only_proof_needs_no_python_in_the_npm_build(npm_build) -> None:
    settings = Settings({"proof": {"test_command": "node --test"}})
    assert proof_settings(settings).python == ""


def test_apply_says_what_to_install_when_the_plan_needs_python(npm_build, tmp_path) -> None:
    plan = tmp_path / "seams.plan.toml"
    plan.write_text('version = 1\nseed = 0\n\n[[module]]\nname = "steps"\npurpose = "Runs steps."\n'
                    'members = ["app/steps.py::step"]\n')
    message = missing_runtime(tmp_path, "seams.plan.toml")
    assert "Python 3.10 or later" in message and message.endswith("Nothing was changed.")


def test_a_plugin_in_the_npm_build_gives_one_line(npm_build) -> None:
    with pytest.raises(ModelError) as caught:
        load({"provider": "acme_models", "model": "big"})
    assert "'acme_models'" in str(caught.value) and "\n" not in str(caught.value)
    assert "pip or uv" in str(caught.value)


def test_the_library_path_goes_back_to_the_users_own(monkeypatch) -> None:
    monkeypatch.setattr(runtime, "frozen", lambda: True)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI123")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/usr/local/lib")
    monkeypatch.setenv("DYLD_LIBRARY_PATH", "/tmp/_MEI123")
    monkeypatch.delenv("DYLD_LIBRARY_PATH_ORIG", raising=False)
    runtime.restore_library_path()
    assert os.environ["LD_LIBRARY_PATH"] == "/usr/local/lib" and "LD_LIBRARY_PATH_ORIG" not in os.environ
    assert "DYLD_LIBRARY_PATH" not in os.environ


def test_the_build_script_names_each_platform_package() -> None:
    root = Path(__file__).resolve().parents[1]
    packages = {folder.name for folder in (root / "npm" / "platforms").iterdir() if folder.is_dir()}
    assert packages == {"darwin-arm64", "linux-arm64", "linux-x64", "win32-x64"}
