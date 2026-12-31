"""Machines with one language runtime for tests that run Seams the way people install it.

The npm machine runs `npx -y codeseams` from a local registry. The pip machine installs the wheel with uv once.
The uvx machine runs `uvx codeseams` itself from a locally built wheel and a seeded uv cache. Each run logs the
programs it starts and, through the same preloaded library, every socket connect and name lookup.
"""

from __future__ import annotations

import itertools
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from alone import (
    _Recorder,
    compile_exec_log,
    logging_proxy,
    npm_registry,
    sandbox_bin,
    seams_packages,
    serving,
    started,
)
from uv_cache import _cached, copy_cached

from codeseams.js_files.js_helper import HelperError, find_node

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"

LOCAL = "127.0.0.1,localhost"
IDENTITY = {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com", "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


@dataclass
class Run:
    """What one run of the installed tool did."""

    code: int
    out: str
    err: str
    programs: list[list[str]]
    network: list[str] = field(default_factory=list)


@dataclass
class Machine:
    """A machine with one language runtime, as the installed tool sees it."""

    command: list[str]
    environment: dict[str, str]
    library: Path
    logs: Path
    install: list[list[str]] = field(default_factory=list)
    registry: _Recorder | None = None
    counter: Iterator[int] = field(default_factory=itertools.count)

    def run(self, cwd: Path, *arguments: str, extra: dict[str, str] | None = None) -> Run:
        """Start the installed tool once, logging every program it starts."""
        environment, log, network = self.environment_for_run(extra)
        result = subprocess.run([*self.command, *arguments], cwd=cwd, env=environment, capture_output=True,
                                encoding="utf-8", stdin=subprocess.DEVNULL, timeout=600, check=False)
        return Run(result.returncode, result.stdout, result.stderr, started(log), net_log(network))

    def environment_for_run(self, extra: dict[str, str] | None = None) -> tuple[dict[str, str], Path, Path]:
        """Return the environment of one logged run, with its program log and its network log."""
        number = next(self.counter)
        log, network = self.logs / f"run-{number}.log", self.logs / f"net-{number}.log"
        environment = {**self.environment, **(extra or {}), "LD_PRELOAD": str(self.library),
                       "SEAMS_EXEC_LOG": str(log), "SEAMS_NET_LOG": str(network)}
        return environment, log, network


def net_log(path: Path) -> list[str]:
    """Return each connect and lookup a logged run made, such as 'connect 127.0.0.1:11434'."""
    if not path.is_file():
        return []
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def _base_environment(home: Path, path: str, proxy: _Recorder) -> dict[str, str]:
    """Return a bare environment: one PATH, an empty home, and a proxy that logs and refuses any request."""
    home.mkdir(parents=True, exist_ok=True)
    proxies = {name: proxy.url for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY")}
    return {"PATH": path, "HOME": str(home), "LANG": "C.UTF-8", "NO_PROXY": LOCAL, "no_proxy": LOCAL,
            "GIT_CONFIG_NOSYSTEM": "1", **proxies}


@pytest.fixture(scope="session")
def exec_library(tmp_path_factory) -> Path:
    """Build the exec logger, or skip when this machine cannot."""
    library = tmp_path_factory.mktemp("exec-log") / "exec_log.so"
    problem = compile_exec_log(library)
    if problem:
        pytest.skip(problem)
    return library


@pytest.fixture(scope="session")
def proxy() -> Iterator[_Recorder]:
    """Log every request that would leave the machine, for the whole session."""
    with serving(logging_proxy()) as server:
        yield server


@pytest.fixture(scope="session")
def seams_executable() -> Path:
    """Build the Linux x64 executable the npm package carries, reusing the last build when nothing changed."""
    if shutil.which("uv") is None:
        pytest.skip("uv is not installed here.")
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import build_npm
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    if build_npm.current_target() != "linux-x64":
        pytest.skip("These tests build the linux-x64 executable.")
    return build_npm.build("linux-x64")


@pytest.fixture(scope="session")
def node_machine(tmp_path_factory, exec_library, proxy, seams_executable) -> Iterator[Machine]:
    """A machine with Node and npm and no Python or uv, where `npx -y codeseams` installs from a local registry."""
    try:
        node = Path(find_node()).resolve()
    except HelperError:
        pytest.skip("Node is not installed here.")
    npm, npx = node.parent / "npm", node.parent / "npx"
    work = tmp_path_factory.mktemp("node-machine")
    packing = {"PATH": f"{node.parent}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(work / "pack-home"),
               "npm_config_cache": str(work / "pack-cache"), "npm_config_update_notifier": "false"}
    packages = seams_packages(str(npm), packing, work / "packs", "linux-x64")
    with serving(npm_registry(packages)) as registry:
        tools = sandbox_bin(work / "bin", {"node": str(node), "npm": str(npm), "npx": str(npx), "sh": "/bin/sh",
                                           "git": shutil.which("git") or "/usr/bin/git"})
        environment = {**_base_environment(work / "home", str(tools), proxy), "npm_config_cache": str(work / "cache"),
                       "npm_config_registry": f"{registry.url}/", "npm_config_proxy": proxy.url,
                       "npm_config_https_proxy": proxy.url, "npm_config_noproxy": LOCAL,
                       "npm_config_update_notifier": "false", "npm_config_fund": "false", "npm_config_audit": "false"}
        machine = Machine([str(tools / "npx"), "-y", "codeseams"], environment, exec_library, work)
        first = machine.run(work, "--version")
        assert first.code == 0, first.err
        machine.install = first.programs
        machine.registry = registry
        yield machine


@pytest.fixture(scope="session")
def python_machine(tmp_path_factory, exec_library, proxy) -> Machine:
    """A machine with Python and no Node, where one `uv pip install` of the codeseams wheel installs the tool."""
    uv = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")
    if not Path(uv).is_file():
        pytest.skip("uv is not installed here.")
    work = tmp_path_factory.mktemp("python-machine")
    source = Path(subprocess.run([uv, "cache", "dir"], capture_output=True, encoding="utf-8", check=True,
                                 env={k: v for k, v in os.environ.items() if k != "UV_CACHE_DIR"}).stdout.strip())
    if not all(_cached(source, name) for name in ("libcst", "pyyaml")):
        pytest.skip("The local uv cache has no libcst or pyyaml, so the install cannot run offline.")
    for name in ("libcst", "pyyaml"):
        copy_cached(source, work / "uv-cache", name)
    subprocess.run([sys.executable, "-m", "hatchling", "build", "-t", "wheel", "-d", str(work / "wheel")], cwd=ROOT,
                   check=True, capture_output=True)
    wheel = next((work / "wheel").glob("codeseams-*.whl"))
    tools = sandbox_bin(work / "bin", {"sh": "/bin/sh", "git": shutil.which("git") or "/usr/bin/git"})
    venv = work / "venv"
    machine = Machine([str(venv / "bin" / "seams")],
                      _base_environment(work / "home", f"{venv / 'bin'}{os.pathsep}{tools}", proxy),
                      exec_library, work)
    installing = {**machine.environment, "PATH": str(tools), "UV_CACHE_DIR": str(work / "uv-cache"),
                  "UV_OFFLINE": "1", "UV_PYTHON_DOWNLOADS": "never", "UV_NO_CONFIG": "1",
                  "LD_PRELOAD": str(exec_library), "SEAMS_EXEC_LOG": str(work / "install.log")}
    for step in (["venv", "--python", sys.executable, str(venv)], ["pip", "install", "--python",
                                                                    str(venv / "bin" / "python"), str(wheel)]):
        result = subprocess.run([uv, *step], env=installing, capture_output=True, encoding="utf-8", check=False)
        assert result.returncode == 0, result.stderr
    machine.install = started(work / "install.log")
    return machine


def _uv_and_cache(work: Path) -> tuple[str, Path]:
    """Return uv and a fresh cache holding only the codeseams dependencies, or skip when uv cannot run offline."""
    uv = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")
    if not Path(uv).is_file() or not (Path(uv).parent / "uvx").is_file():
        pytest.skip("uv and uvx are not installed here.")
    source = Path(subprocess.run([uv, "cache", "dir"], capture_output=True, encoding="utf-8", check=True,
                                 env={k: v for k, v in os.environ.items() if k != "UV_CACHE_DIR"}).stdout.strip())
    if not all(_cached(source, name) for name in ("libcst", "pyyaml")):
        pytest.skip("The local uv cache has no libcst or pyyaml, so uvx cannot run offline.")
    for name in ("libcst", "pyyaml"):
        copy_cached(source, work / "uv-cache", name)
    return uv, work / "uv-cache"


@pytest.fixture(scope="session")
def uvx_machine(tmp_path_factory, exec_library, proxy) -> Machine:
    """A machine with uv and no Node, where the literal `uvx codeseams` runs a locally built wheel.

    uv finds the wheel through UV_FIND_LINKS and everything else in a cache seeded with the dependencies alone, so
    nothing is fetched. The first run, which unpacks the tool into the cache, is kept as the install log.
    """
    work = tmp_path_factory.mktemp("uvx-machine")
    uv, cache = _uv_and_cache(work)
    subprocess.run([sys.executable, "-m", "hatchling", "build", "-t", "wheel", "-d", str(work / "wheel")], cwd=ROOT,
                   check=True, capture_output=True)
    programs = {name: shutil.which(name) or f"/usr/bin/{name}" for name in ("git", "realpath", "dirname")}
    tools = sandbox_bin(work / "bin", {"uv": uv, "uvx": str(Path(uv).parent / "uvx"), "sh": "/bin/sh", **programs})
    environment = {**_base_environment(work / "home", str(tools), proxy), "UV_CACHE_DIR": str(cache),
                   "UV_OFFLINE": "1", "UV_FIND_LINKS": str(work / "wheel"), "UV_NO_CONFIG": "1",
                   "UV_PYTHON": getattr(sys, "_base_executable", sys.executable), "UV_PYTHON_DOWNLOADS": "never"}
    machine = Machine([str(tools / "uvx"), "codeseams"], environment, exec_library, work)
    first = machine.run(work, "--version")
    assert first.code == 0, first.err
    machine.install = first.programs
    return machine


def _repo(root: Path, source: Path | None, plan: Path | None = None, files: dict[str, str] | None = None) -> Path:
    """Make a git repository with one commit from a fixture folder or files, and a plan next to it uncommitted."""
    if source is None:
        root.mkdir(parents=True)
    else:
        shutil.copytree(source, root)
    for name, text in (files or {}).items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    environment = {**os.environ, **IDENTITY}
    for step in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "Start"]):
        subprocess.run(["git", *step], cwd=root, env=environment, check=True, capture_output=True)
    if plan is not None:
        shutil.copy2(plan, root / "seams.plan.toml")
    return root


def python_repo(tmp_path: Path) -> Path:
    """The Python shop fixture with a plan that splits it into six modules."""
    return _repo(tmp_path / "python", FIXTURES / "alone_py", FIXTURES / "alone_py.plan.toml")


def js_repo(tmp_path: Path) -> Path:
    """The plain JavaScript till fixture with its plan."""
    return _repo(tmp_path / "javascript", FIXTURES / "js_move_plain" / "before", FIXTURES / "js_move_plain" / "seams.plan.toml")


def ts_repo(tmp_path: Path) -> Path:
    """The TypeScript shop fixture with its plan. Its own test command type-checks it."""
    return _repo(tmp_path / "typescript", FIXTURES / "js_move" / "before", FIXTURES / "js_move" / "seams.plan.toml")


