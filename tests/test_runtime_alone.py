"""Test that each install needs only its own language: the pip install on Python alone, the npm install on Node alone.

Each run starts the installed tool with only the allowed runtime on the PATH and an exec log on every program the
run starts, install included. A run fails when it starts the other language's runtime or asks the other
language's registry for anything.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
from alone import (
    NODE_PROGRAMS,
    NPM_HOSTS,
    PYTHON_HOSTS,
    PYTHON_PROGRAMS,
    _Recorder,
    runtimes_started,
    serving,
    tree_state,
)
from machines import Machine, Run, _repo, js_repo, python_repo, ts_repo

from codeseams.js_files.js_helper import find_node

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
TS_MORPH = ROOT / "js" / "node_modules" / "ts-morph" / "dist" / "ts-morph.js"
# Every seams command with the exit code README.md documents for it on a fixture with a valid plan and no model.
COMMANDS = (
    (("--version",), 0),
    (("score", "--facts"), 0),
    (("packages",), 0),
    (("check",), 0),
    (("apply",), 0),
    (("undo",), 0),
    (("untangle",), 2),
    (("models",), 2),
)

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="The exec log uses LD_PRELOAD, which is Linux only.")


def mixed_repo(root: Path, main: str, model: str, others: int = 4) -> Path:
    """A repository with 10 files in the *main* language ('py' or 'ts'), *others* in the other, and a model set."""
    def python(number: int) -> str:
        return f'"""Handle part {number}."""\n\n\ndef step_{number}(value):\n    return value + {number}\n'

    def typescript(number: int) -> str:
        return f"// Show view {number}.\nexport function view{number}(value: number): number {{\n  return value * {number};\n}}\n"

    counts = {"py": 10, "ts": others} if main == "py" else {"py": others, "ts": 10}
    files = {f"app/part{n}.py": python(n) for n in range(counts["py"])}
    files.update({f"web/view{n}.ts": typescript(n) for n in range(counts["ts"])})
    files["seams.toml"] = f'[proof]\ntest_command = "true"\n\n{model}'
    return _repo(root, None, files=files)


def _model(machine: str) -> str:
    """Return the seams.toml model table that runs the fake command model with the machine's own runtime."""
    if machine == "node":
        argv = ["node", str(FIXTURES / "fake_command_model.mjs")]
    else:
        argv = ["python", str(FIXTURES / "fake_command_model.py"), "1000000"]
    return f"[model]\nprovider = \"command\"\nargv = {json.dumps(argv)}\n"


def assert_alone(run: Run, forbidden, proxy: _Recorder, hosts: tuple[str, ...]) -> None:
    """Fail when the run started the other language's runtime or asked the other registry for anything."""
    assert runtimes_started(run.programs, forbidden) == [], run.err
    assert not [seen for seen in proxy.seen if any(host in seen for host in hosts)]


def run_every_command(machine: Machine, repo: Path, forbidden, proxy: _Recorder, hosts: tuple[str, ...],
                      extra: dict[str, str] | None = None, model: str = "") -> list[str]:
    """Run each seams command in turn and return the ones whose exit code is not the documented one."""
    wrong = []
    for arguments, expected in COMMANDS:
        run = machine.run(repo, *arguments, extra=extra)
        assert_alone(run, forbidden, proxy, hosts)
        if run.code != expected:
            wrong.append(f"seams {' '.join(arguments)} exited {run.code}, not {expected}: {run.err[-400:]}")
    (repo / "seams.plan.toml").unlink()
    for arguments, expected in ((("plan",), 0), (("plan", "--check"), 1)):
        run = machine.run(repo, *arguments, extra=extra)
        assert_alone(run, forbidden, proxy, hosts)
        if run.code != expected:
            wrong.append(f"seams {' '.join(arguments)} exited {run.code}, not {expected}: {run.err[-400:]}")
    with (repo / "seams.toml").open("a", encoding="utf-8") as settings:
        settings.write(f"\n{model}")
    run = machine.run(repo, "score", "--seed", "1", extra=extra)
    assert_alone(run, forbidden, proxy, hosts)
    if run.code != 0 or "Scored" not in run.out:
        wrong.append(f"seams score exited {run.code}, not 0: {run.err[-400:]}")
    run = machine.run(repo, "models", "test", extra=extra)
    assert_alone(run, forbidden, proxy, hosts)
    if run.code != 0 or "Ranking: " not in run.out:
        wrong.append(f"seams models test exited {run.code}, not 0: {run.err[-400:]}")
    return wrong


# Criterion 1. With Python and no Node, each command exits with its documented code after one pip install.


def test_pip_install_runs_every_command_on_a_python_repo_with_no_node(python_machine, proxy, tmp_path) -> None:
    """Each command gives its documented exit code, and no run starts Node or npm."""
    repo = python_repo(tmp_path)
    wrong = run_every_command(python_machine, repo, NODE_PROGRAMS, proxy, NPM_HOSTS, model=_model("python"))
    assert wrong == []


# Criterion 2. With Node and no Python or uv, each command does the same through `npx -y codeseams`.


@pytest.mark.parametrize("make", [js_repo, ts_repo], ids=["javascript", "typescript"])
def test_npx_runs_every_command_on_js_and_ts_repos_with_no_python(node_machine, proxy, tmp_path, make) -> None:
    """Each command gives its documented exit code, and no run starts Python, pip or uv."""
    repo = make(tmp_path)
    extra = {"SEAMS_TS_MORPH": str(TS_MORPH)}  # The TypeScript fixture's own test command type-checks with it.
    wrong = run_every_command(node_machine, repo, PYTHON_PROGRAMS, proxy, PYTHON_HOSTS, extra, _model("node"))
    assert wrong == []


def test_the_npm_package_carries_its_executable_and_reads_js_with_the_users_node(node_machine, tmp_path) -> None:
    """The executable comes from the platform package and runs the helper with the Node that runs npx."""
    run = node_machine.run(js_repo(tmp_path), "score", "--facts", "--json")
    assert run.code == 0, run.err
    assert json.loads(run.out)["source_files"] >= 5
    executables = [item[0] for item in run.programs if Path(item[0]).name == "seams"]
    assert executables and all("codeseams-linux-x64" in path for path in executables)
    helpers = [item for item in run.programs if item[-1].endswith("helper.mjs")]
    assert helpers and all("node_modules/codeseams/helper" in item[-1] for item in helpers)


# Criterion 3. Neither run, install included, starts the other runtime or asks the other language's registry.


def test_the_npm_install_and_its_runs_start_no_python_and_ask_only_the_npm_registry(node_machine, proxy) -> None:
    """The npx install fetched only npm packages and started no Python, pip or uv."""
    assert runtimes_started(node_machine.install, PYTHON_PROGRAMS) == []
    assert any(Path(item[0]).name == "node" for item in node_machine.install)
    served = {"/" + name.replace("/", "%2f") for name in node_machine.registry.packages}
    asked = [path for path in node_machine.registry.seen if not path.startswith("/-/tarball/")]
    assert asked and all(path in served for path in asked), asked
    assert not [seen for seen in proxy.seen if any(host in seen for host in PYTHON_HOSTS)]


def test_the_pip_install_and_its_runs_start_no_node_and_ask_no_npm_registry(python_machine, proxy) -> None:
    """The uv install started no Node or npm, and nothing asked an npm host."""
    assert runtimes_started(python_machine.install, NODE_PROGRAMS) == []
    assert not [seen for seen in proxy.seen if any(host in seen for host in NPM_HOSTS)]


def test_no_run_sent_any_request_off_the_machine(node_machine, python_machine, proxy) -> None:
    """With no model or a local one, nothing in either install went past localhost."""
    assert proxy.seen == []


# Criterion 4. With the other runtime missing, score scores what it can and says what was left out.


def test_python_install_without_node_scores_the_python_files_and_leaves_out_the_ts(python_machine, proxy, tmp_path) -> None:
    """10 Python and 4 TypeScript files with no Node: the 10 are scored, the 4 left out, and exit 0."""
    repo = mixed_repo(tmp_path / "mixed", "py", _model("python"))
    facts = python_machine.run(repo, "score", "--facts", "--json")
    assert facts.code == 0 and json.loads(facts.out)["source_files"] == 10
    run = python_machine.run(repo, "score", "--seed", "1", "--format", "json")
    assert_alone(run, NODE_PROGRAMS, proxy, NPM_HOSTS)
    assert run.code == 0, run.err
    assert run.err.count("Left out 4 JavaScript or TypeScript files.") == 1
    assert "Node 18 or newer" in run.err and len(run.err.strip().splitlines()) == 1
    assert {item["answer_file"].rpartition(".")[2] for item in json.loads(run.out)["questions"]} == {"py"}


def test_npm_install_without_python_scores_the_ts_files_and_leaves_out_the_python(node_machine, proxy, tmp_path) -> None:
    """10 TypeScript and 4 Python files with no Python: the 10 are scored, the 4 left out, and exit 0."""
    repo = mixed_repo(tmp_path / "mixed", "ts", _model("node"))
    facts = node_machine.run(repo, "score", "--facts", "--json")
    assert facts.code == 0 and json.loads(facts.out)["source_files"] == 10
    run = node_machine.run(repo, "score", "--seed", "1", "--format", "json")
    assert_alone(run, PYTHON_PROGRAMS, proxy, PYTHON_HOSTS)
    assert run.code == 0, run.err
    assert run.err.count("Left out 4 Python files.") == 1
    assert "Python 3.10 or later" in run.err and len(run.err.strip().splitlines()) == 1
    assert {item["answer_file"].rpartition(".")[2] for item in json.loads(run.out)["questions"]} == {"ts"}


# Criterion 5. A plan that touches a language whose runtime is missing changes nothing and exits 2.


def test_python_install_without_node_refuses_a_ts_plan_and_changes_nothing(python_machine, proxy, tmp_path) -> None:
    """The TypeScript plan needs Node, so apply says to install it, exits 2 and leaves every file as it was."""
    repo = ts_repo(tmp_path)
    before = tree_state(repo)
    run = python_machine.run(repo, "apply")
    assert_alone(run, NODE_PROGRAMS, proxy, NPM_HOSTS)
    assert run.code == 2
    assert "Node 18 or newer" in run.err and "Nothing was changed." in run.err
    assert tree_state(repo) == before


def test_npm_install_without_python_refuses_a_python_plan_and_changes_nothing(node_machine, proxy, tmp_path) -> None:
    """A plan placing Python code needs Python, so apply says to install it, exits 2 and leaves every file."""
    repo = mixed_repo(tmp_path / "mixed", "ts", "")
    (repo / "seams.plan.toml").write_text('version = 1\nseed = 0\n\n[[module]]\nname = "steps"\n'
                                          'purpose = "Runs the steps."\nmembers = ["app/part0.py::step_0"]\n')
    before = tree_state(repo)
    run = node_machine.run(repo, "apply")
    assert_alone(run, PYTHON_PROGRAMS, proxy, PYTHON_HOSTS)
    assert run.code == 2
    assert "Python 3.10 or later" in run.err and "Nothing was changed." in run.err
    assert tree_state(repo) == before


# Criterion 6. The built-in providers pass the same stub-server tests in both installs, and a Python plugin named
# in the npm install gives one line, not a stack trace.


STUB_KEY = "SEAMS_STUB_KEY"


class _StubModel(BaseHTTPRequestHandler):
    """Answer each built-in provider's chat request like the fake command model, or fail when told to."""

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append(self.path)
        model = request.get("model") or self.path.partition("/models/")[2].partition(":")[0]
        if model == "broken" or not _key_sent(self.path, self.headers):
            self.send_error(500, "The stub model is broken on purpose.")
            return
        body = json.dumps(_stub_reply(self.path, _answer(_prompt(request)))).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_: object) -> None:
        return


def _key_sent(path: str, headers) -> bool:
    """The cloud providers must carry the stub key in their own header, the local ones need none."""
    if path == "/v1/messages":
        return headers.get("x-api-key") == "stub-key" and headers.get("anthropic-version") == "2023-06-01"
    if path.endswith(":generateContent"):
        return headers.get("x-goog-api-key") == "stub-key"
    return True


def _prompt(request: dict) -> str:
    """Join the text of an OpenAI, Ollama, Anthropic or Gemini request."""
    if "contents" in request:
        texts = [part["text"] for turn in request["contents"] for part in turn["parts"]]
        system = [part["text"] for part in request.get("systemInstruction", {}).get("parts", [])]
        return "\n\n".join(system + texts)
    system = [request["system"]] if request.get("system") else []
    return "\n\n".join(system + [message["content"] for message in request["messages"]])


def _answer(prompt: str) -> str:
    """Answer a planning or guessing prompt as the fake command model would."""
    sys.path.insert(0, str(FIXTURES))
    import fake_command_model as fake

    return fake.plan_answer(prompt, 1000000) if "\nDEFINITIONS\n" in prompt else fake.guess_answer(prompt)


def _stub_reply(path: str, text: str) -> dict:
    """Shape the answer like the provider whose endpoint was called."""
    if path == "/api/chat":
        return {"message": {"content": text}, "prompt_eval_count": 10, "eval_count": 5}
    if path == "/v1/messages":
        return {"content": [{"type": "text", "text": text}], "usage": {"input_tokens": 10, "output_tokens": 5}}
    if path.endswith(":generateContent"):
        return {"candidates": [{"content": {"parts": [{"text": text}]}}],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5}}
    return {"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


@pytest.fixture
def stub_model() -> Iterator[_Recorder]:
    """Serve a stub model on localhost for one test."""
    with serving(_Recorder(_StubModel)) as server:
        yield server


def _provider(name: str, machine: str, url: str, model: str) -> str:
    """Return the model table for one built-in provider."""
    if name == "command":
        return _model(machine)
    base = f"{url}/v1" if name == "openai_compatible" else url
    key = f'api_key_env = "{STUB_KEY}"\n' if name in {"anthropic", "gemini"} else ""
    return f'[model]\nprovider = "{name}"\nbase_url = "{base}"\nmodel = "{model}"\n{key}'


@pytest.mark.parametrize("machine_name", ["python", "node"])
@pytest.mark.parametrize("provider", ["openai_compatible", "ollama", "anthropic", "gemini", "command"])
def test_built_in_providers_score_the_same_way_in_both_installs(
    request, machine_name, provider, stub_model, proxy, tmp_path,
) -> None:
    """Each provider scores a repo against the stub, and a broken model stops with exit 2 and one line."""
    machine = request.getfixturevalue(f"{machine_name}_machine")
    forbidden, hosts = (PYTHON_PROGRAMS, PYTHON_HOSTS) if machine_name == "node" else (NODE_PROGRAMS, NPM_HOSTS)
    main = "ts" if machine_name == "node" else "py"
    repo = mixed_repo(tmp_path / "good", main, _provider(provider, machine_name, stub_model.url, "stub"))
    run = machine.run(repo, "score", "--seed", "1", "--format", "json", extra={STUB_KEY: "stub-key"})
    assert_alone(run, forbidden, proxy, hosts)
    assert run.code == 0, run.err
    assert json.loads(run.out)["question_count"] >= 3
    assert (provider == "command") == (stub_model.seen == [])
    if provider == "command":
        return
    endpoint = {"openai_compatible": "/v1/chat/completions", "ollama": "/api/chat", "anthropic": "/v1/messages",
                "gemini": "/v1beta/models/stub:generateContent"}[provider]
    assert set(stub_model.seen) == {endpoint}
    broken = mixed_repo(tmp_path / "broken", main, _provider(provider, machine_name, stub_model.url, "broken"), 0)
    run = machine.run(broken, "score", "--seed", "1", extra={STUB_KEY: "stub-key"})
    assert run.code == 2 and "Traceback" not in run.err
    ahead, stop = run.err.strip().splitlines()
    assert ahead.startswith("This should take about ") and stop.startswith("Score error:")


def test_a_python_plugin_named_in_the_npm_install_gives_one_line(node_machine, proxy, tmp_path) -> None:
    """A provider that is not built in would be a Python plugin, which the npm install cannot load."""
    repo = mixed_repo(tmp_path / "plugin", "ts", '[model]\nprovider = "acme_models"\nmodel = "big"\n')
    run = node_machine.run(repo, "score", "--seed", "1")
    assert_alone(run, PYTHON_PROGRAMS, proxy, PYTHON_HOSTS)
    assert run.code == 2 and "Traceback" not in run.err
    lines = run.err.strip().splitlines()
    assert len(lines) == 1 and "'acme_models'" in lines[0] and "Python plugin" in lines[0]
    assert "pip or uv" in lines[0]


def test_the_exec_log_catches_a_run_that_starts_the_other_runtime(python_machine, tmp_path) -> None:
    """Handing the Python install a Node shows up as a forbidden program, so the checks above can fail."""
    node = Path(find_node()).resolve()
    extra = {"SEAMS_NODE": str(node), "SEAMS_JS_HELPER": str(ROOT / "js" / "helper.mjs")}
    run = python_machine.run(js_repo(tmp_path), "score", "--facts", extra=extra)
    assert run.code == 0, run.err
    assert runtimes_started(run.programs, NODE_PROGRAMS) == [f"{node} {node} {ROOT / 'js' / 'helper.mjs'}"]
