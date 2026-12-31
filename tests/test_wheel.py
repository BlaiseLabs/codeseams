"""The built Python package reads a project with both languages, as people get it from PyPI and not from this folder."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from codeseams.js_files.js_helper import HelperError, find_node

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def unpacked(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the wheel and unpack it somewhere the source folder can't help it."""
    if not (ROOT / "js" / "node_modules").is_dir():
        pytest.skip("npm ci --prefix js has not been run here.")
    work = tmp_path_factory.mktemp("wheel")
    subprocess.run([sys.executable, "-m", "hatchling", "build", "-t", "wheel", "-d", str(work)], cwd=ROOT, check=True, capture_output=True)
    with zipfile.ZipFile(next(work.glob("*.whl"))) as wheel:
        wheel.extractall(work / "site")
    return work / "site"


def _seams(site: Path, project: Path, *arguments: str, **extra: str) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "PYTHONPATH": str(site), **extra}
    environment.pop("SEAMS_JS_HELPER", None)
    return subprocess.run([sys.executable, "-m", "codeseams", *arguments], cwd=project, env=environment, capture_output=True, text=True, check=False)


def test_the_wheel_reads_javascript_with_the_users_node_and_says_so_without_one(unpacked: Path, tmp_path: Path) -> None:
    try:
        node = find_node()
    except HelperError:
        pytest.skip("Node is not installed here.")
    (tmp_path / "a.py").write_text('"""Say hi."""\n')
    (tmp_path / "b.ts").write_text("/** Say hi. */\nexport const a = 1;\n")
    done = _seams(unpacked, tmp_path, "score", "--facts", SEAMS_NODE=node)
    assert done.returncode == 0 and "in 2 files" in done.stdout, done.stderr
    empty = tmp_path / "home"
    empty.mkdir()
    (empty / "git").symlink_to(shutil.which("git") or "/usr/bin/git")
    done = _seams(unpacked, tmp_path, "score", "--facts", PATH=str(empty), HOME=str(empty), SEAMS_NODE="")
    assert done.returncode == 0 and "in 1 files" in done.stdout and "Node" in done.stderr


def test_the_wheel_holds_no_stray_files(unpacked: Path) -> None:
    names = {path.name for path in (unpacked / "codeseams").iterdir()}
    assert not names & {"pyproject.toml", "uv.lock", ".git"}
