"""Shared fixtures: seeded uv and npm caches for offline installs, and the machines that run each install."""

from __future__ import annotations

import os
import shutil
import sys

import pytest

# The machines that run Seams as each install runs it, shared by every test that needs one.
from machines import exec_library, node_machine, proxy, python_machine, seams_executable, uvx_machine  # noqa: F401
from npm_cache import PACKAGES
from npm_cache import seed as seed_npm
from uv_cache import BUILD_PACKAGES, TEST_PACKAGES, seed

from codeseams.model_commands import local_model
from codeseams.packaging.package_js_spec import npm_command

# Nothing listens here, so any request uv tried to make would fail at once instead of reaching a registry.
DEAD_PROXY = "http://127.0.0.1:9"


@pytest.fixture(autouse=True)
def no_local_model_server(monkeypatch):
    """Keep a real Ollama or LM Studio on the test machine out of every in-process run that searches for one.

    Tests that want a local server pass their fake servers' addresses, which this leaves alone.
    """
    monkeypatch.setattr(local_model.find_local_model, "__defaults__",
                        (DEAD_PROXY, DEAD_PROXY, local_model.PROBE_SECONDS))


@pytest.fixture(scope="session")
def seeded_uv_cache(tmp_path_factory):
    """Seed one uv cache with the build backend and pytest for the whole session, or say why not."""
    target = tmp_path_factory.mktemp("uv-cache")
    problem = seed(target, BUILD_PACKAGES + TEST_PACKAGES)
    return target, problem


@pytest.fixture
def standalone(seeded_uv_cache, monkeypatch):
    """Point uv at the seeded cache and away from the network, or skip the test when uv cannot run offline."""
    cache, problem = seeded_uv_cache
    if problem:
        pytest.skip(problem)
    environment = {"UV_CACHE_DIR": str(cache), "UV_PYTHON_DOWNLOADS": "never", "UV_PYTHON": sys.executable,
                   "HTTP_PROXY": DEAD_PROXY, "HTTPS_PROXY": DEAD_PROXY, "ALL_PROXY": DEAD_PROXY, "NO_PROXY": "",
                   "UV_HTTP_RETRIES": "0"}
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("UV_FIND_LINKS", raising=False)
    monkeypatch.delenv("PIP_FIND_LINKS", raising=False)
    return cache


@pytest.fixture(scope="session")
def seeded_npm_cache(tmp_path_factory):
    """Seed one npm cache with the made-up packages for the whole session, or say why not."""
    npm = npm_command()
    if npm is None:
        return None, None, "npm is not installed here."
    target = tmp_path_factory.mktemp("npm-cache")
    return target, seed_npm(target, npm, tuple(PACKAGES)), ""


@pytest.fixture
def npm_cache(seeded_npm_cache, tmp_path, monkeypatch):
    """Give the test its own copy of the seeded npm cache and point npm at it, offline, with no registry to reach."""
    cache, registry, problem = seeded_npm_cache
    if problem:
        pytest.skip(problem)
    copy = tmp_path / "npm-cache"
    shutil.copytree(cache, copy)
    for key, value in {"npm_config_cache": str(copy), "npm_config_registry": registry,
                       "npm_config_update_notifier": "false", "HTTP_PROXY": DEAD_PROXY, "HTTPS_PROXY": DEAD_PROXY,
                       "npm_config_proxy": DEAD_PROXY, "npm_config_https_proxy": DEAD_PROXY}.items():
        monkeypatch.setenv(key, value)
    return copy


@pytest.fixture(autouse=True)
def _project_python_first_on_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Proof commands in tests say `python`. Make that the interpreter running the tests, so they do not depend on a
    `python` command being installed on the machine."""
    folder = os.path.dirname(sys.executable)
    monkeypatch.setenv("PATH", folder + os.pathsep + os.environ.get("PATH", ""))


@pytest.fixture(autouse=True)
def _own_state(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Keep what Seams learns about model speed out of the developer's own folder, and out of the next test."""
    monkeypatch.setenv("SEAMS_STATE_DIR", str(tmp_path_factory.mktemp("state")))
