"""Test the first run of each install: `uvx codeseams score` from a locally built wheel and `npx -y codeseams score`
from a locally packed npm package, in repos with no Seams settings.

Requirement 'Runs with one command and no account'. Fake model servers take the real ports 11434 and 1234, so these
tests skip when something already listens there. Every run logs each socket connect and name lookup through a
preloaded library, so a request that goes around the proxy still shows. Linux only.
"""

from __future__ import annotations

import os
import pty
import re
import select
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from alone import NODE_PROGRAMS, PYTHON_PROGRAMS, runtimes_started, started
from machines import FIXTURES, LOCAL, Machine, Run, _repo, net_log
from model_servers import fake_server, port_is_free

from codeseams.model_commands.local_model import NO_MODEL_HINT

ROOT = Path(__file__).resolve().parents[1]
PROMPT_WORDS = r"(?i)log ?in|sign.?in|sign.?up|e-?mail|api.?key|password|account"
PROBES = {"connect 127.0.0.1:11434", "connect 127.0.0.1:1234"}
LOCAL_NAMES = {"lookup 127.0.0.1", "lookup localhost", "lookup ::1"}
# Each install with the fixture repos it scores: the uvx install on Python, the npx install on JS and TS.
CASES = [("uvx_machine", "alone_py"), ("node_machine", "js_move_plain/before"), ("node_machine", "js_move/before")]
IDS = ["uvx-python", "npx-javascript", "npx-typescript"]

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="The connect log uses LD_PRELOAD, which is Linux only.")


@pytest.fixture
def real_ports() -> None:
    """Skip when a real Ollama or LM Studio, or anything else, holds the ports the first run probes."""
    if not (port_is_free(11434) and port_is_free(1234)):
        pytest.skip("Something listens on 11434 or 1234 here, so the fake servers cannot take those ports.")


def bare_repo(tmp_path: Path, fixture: str) -> Path:
    """Copy a fixture repo with its Seams settings and plan taken away, and commit it."""
    source = tmp_path / "source"
    shutil.copytree(FIXTURES / fixture, source, ignore=shutil.ignore_patterns("seams.toml", "seams.plan.toml"))
    return _repo(tmp_path / "repo", source)


def setup(request, name: str, fixture: str, tmp_path: Path) -> tuple[Machine, Path]:
    return request.getfixturevalue(name), bare_repo(tmp_path, fixture)


def off_machine(run: Run, machine: Machine, allowed: set[str]) -> list[str]:
    """Return each connect or lookup that went to anything but *allowed*, unix sockets and the local registry.

    The npx machine's registry stands in for registry.npmjs.org, so asking it is npm's own fetch, not Seams.
    """
    registry = {f"connect {machine.registry.url.removeprefix('http://')}"} if machine.registry else set()
    return [line for line in run.network
            if line not in allowed | registry | LOCAL_NAMES and not line.startswith("connect unix:")]


def forbidden_runtime(name: str):
    return NODE_PROGRAMS if name == "uvx_machine" else PYTHON_PROGRAMS


# Criterion 1 and 2. On a repo with no settings and no model server, each command exits 0 and prints the structure
# facts. Criterion 4. That run contacts only localhost, and only the two probe ports.


@pytest.mark.parametrize(("name", "fixture"), CASES, ids=IDS)
def test_no_model_prints_the_facts_exits_0_and_contacts_only_the_two_probes(
    request, name, fixture, tmp_path, proxy, real_ports,
) -> None:
    machine, repo = setup(request, name, fixture, tmp_path)
    started_at = time.monotonic()
    run = machine.run(repo, "score")
    assert run.code == 0, run.err
    assert time.monotonic() - started_at < 60
    assert "Largest file:" in run.out and "Functions over complexity budget:" in run.out
    assert run.out.rstrip("\n").splitlines()[-1] == NO_MODEL_HINT
    assert (run.out + run.err).count(NO_MODEL_HINT) == 1
    assert off_machine(run, machine, PROBES) == []
    assert PROBES <= set(run.network), run.network
    assert proxy.seen == []
    assert runtimes_started(run.programs, forbidden_runtime(name)) == []


# Criterion 1 and 2. With a model server on localhost, the same command prints the score line. Criterion 4. It
# contacts only that server, and LM Studio is not asked once Ollama answers.


@pytest.mark.parametrize(("name", "fixture"), CASES, ids=IDS)
def test_a_local_ollama_gives_the_score_line_and_nothing_else_is_contacted(
    request, name, fixture, tmp_path, proxy, real_ports,
) -> None:
    machine, repo = setup(request, name, fixture, tmp_path)
    with fake_server("ollama", ["llama3.2:3b"], port=11434) as ollama:
        run = machine.run(repo, "score", "--seed", "1")
    assert run.code == 0, run.err
    assert "Median lines read:" in run.out and "First-file hit rate:" in run.out
    assert "Model ollama/llama3.2:3b (guess)" in run.out.splitlines()
    assert "Using Ollama at localhost:11434 with the model llama3.2:3b" in run.err
    assert set(ollama.seen) == {"GET /api/tags", "POST /api/chat"}
    assert off_machine(run, machine, {"connect 127.0.0.1:11434"}) == []
    assert "connect 127.0.0.1:1234" not in run.network
    assert proxy.seen == []


# Criterion 4. With a configured model, the run also contacts that model's address and nothing else. The model
# sits on 127.0.0.2, so it can be told apart from the probes on 127.0.0.1, and a fake Ollama on 11434 must not be
# asked. A JavaScript or TypeScript repo keeps the setting in seams.toml.


@pytest.fixture
def second_address() -> str:
    """Return a loopback address other than 127.0.0.1, or skip when this machine has none."""
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.2", 0))
        except OSError:
            pytest.skip("This machine cannot listen on 127.0.0.2.")
    return "127.0.0.2"


@pytest.mark.parametrize(("name", "fixture"), CASES, ids=IDS)
def test_a_configured_model_is_the_only_address_contacted(
    request, name, fixture, tmp_path, proxy, real_ports, second_address,
) -> None:
    machine, repo = setup(request, name, fixture, tmp_path)
    with fake_server("ollama", ["llama3.2"], port=11434) as local, \
            fake_server("lmstudio", ["phi-4"], host=second_address) as model:
        (repo / "seams.toml").write_text(f'[model]\nprovider = "openai_compatible"\nbase_url = "{model.url}/v1"\n'
                                         'model = "phi-4"\n')
        # The test machine sends everything past 127.0.0.1 to the logging proxy, as a user's proxy setting would.
        direct = {"NO_PROXY": f"{LOCAL},{second_address}", "no_proxy": f"{LOCAL},{second_address}"}
        run = machine.run(repo, "score", "--seed", "1", extra=direct)
    assert run.code == 0, run.err
    assert "Median lines read:" in run.out and "Using" not in run.err
    assert local.seen == [] and set(model.seen) == {"POST /v1/chat/completions"}
    address = model.url.removeprefix("http://")
    assert off_machine(run, machine, {f"connect {address}", f"lookup {second_address}"}) == []
    assert f"connect {address}" in run.network
    assert proxy.seen == []


# Criterion 3. With stdin closed, and again on a pseudo-terminal with no input, each command finishes without
# waiting and asks for no login, email, key or sign-up.


def run_stdin_closed(machine: Machine, cwd: Path, *arguments: str) -> Run:
    """Run with file descriptor 0 closed, not just empty."""
    environment, log, network = machine.environment_for_run()
    command = ["/bin/sh", "-c", 'exec "$@" 0<&-', "sh", *machine.command, *arguments]
    result = subprocess.run(command, cwd=cwd, env=environment, capture_output=True, encoding="utf-8", timeout=120,
                            check=False)
    return Run(result.returncode, result.stdout, result.stderr, started(log), net_log(network))


def run_on_terminal(machine: Machine, cwd: Path, *arguments: str, limit: float = 120) -> Run:
    """Run with stdin, stdout and stderr on a pseudo-terminal that nobody types into. Fail if it outlives *limit*."""
    environment, log, network = machine.environment_for_run({"TERM": "xterm"})
    leader, follower = pty.openpty()
    process = subprocess.Popen([*machine.command, *arguments], cwd=cwd, env=environment, stdin=follower,
                               stdout=follower, stderr=follower, close_fds=True)
    os.close(follower)
    output, deadline = bytearray(), time.monotonic() + limit
    while time.monotonic() < deadline:
        ready, _, _ = select.select([leader], [], [], 0.5)
        if ready:
            try:
                chunk = os.read(leader, 65536)
            except OSError:
                break
            if not chunk:
                break
            output.extend(chunk)
        elif process.poll() is not None:
            break
    else:
        process.kill()
        pytest.fail(f"The run waited on the terminal for {limit} seconds: {output.decode(errors='replace')[-400:]}")
    os.close(leader)
    code = process.wait(timeout=30)
    return Run(code, output.decode("utf-8", errors="replace"), "", started(log), net_log(network))


@pytest.mark.parametrize(("name", "fixture"), CASES, ids=IDS)
@pytest.mark.parametrize("how", ["stdin-closed", "terminal"])
def test_runs_finish_without_input_and_ask_for_no_account(request, name, fixture, how, tmp_path, real_ports) -> None:
    machine, repo = setup(request, name, fixture, tmp_path)
    started_at = time.monotonic()
    run = run_stdin_closed(machine, repo, "score") if how == "stdin-closed" else run_on_terminal(machine, repo, "score")
    assert time.monotonic() - started_at < 60
    assert run.code == 0, run.out + run.err
    assert NO_MODEL_HINT.split(".")[0] in run.out.replace("\r\n", "\n").replace("\n", " ")
    assert not re.search(PROMPT_WORDS, run.out + run.err), run.out + run.err


# The fetch. After the first run fills the cache, a run asks no package registry again.


def test_a_warm_npx_run_asks_the_registry_only_for_the_latest_version(node_machine, tmp_path, real_ports) -> None:
    """npx asks the registry for the codeseams document on every run to see if a newer version is out. That is npm,
    before Seams starts, and it fetches no tarball. With npm's prefer-offline setting it asks nothing."""
    repo = bare_repo(tmp_path, "js_move_plain/before")
    before = len(node_machine.registry.seen)
    run = node_machine.run(repo, "score")
    assert run.code == 0, run.err
    assert node_machine.registry.seen[before:] == ["/codeseams"]
    before = len(node_machine.registry.seen)
    run = node_machine.run(repo, "score", extra={"npm_config_prefer_offline": "true"})
    assert run.code == 0, run.err
    assert node_machine.registry.seen[before:] == []


def test_a_warm_uvx_run_works_offline_from_the_cache(uvx_machine, tmp_path, real_ports) -> None:
    """UV_OFFLINE is set for every uvx run, so this passing means nothing was fetched after the first run."""
    assert uvx_machine.environment["UV_OFFLINE"] == "1"
    run = uvx_machine.run(bare_repo(tmp_path, "alone_py"), "score")
    assert run.code == 0, run.err
