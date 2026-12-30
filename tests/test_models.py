"""Test built-in model providers against local, deterministic fixtures."""

from __future__ import annotations

import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any, ClassVar

import pytest

from codeseams.models import (
    Anthropic,
    Command,
    Gemini,
    ModelError,
    ModelTimeout,
    Ollama,
    OpenAICompatible,
    Recorded,
    Usage,
    ask_json,
    load,
)
from codeseams.models.api import Message
from codeseams.models.ollama import estimate_tokens


class _Server(BaseHTTPRequestHandler):
    requests: ClassVar[list[tuple[str, dict[str, Any]]]] = []
    headers_seen: ClassVar[list[dict[str, str]]] = []
    responses: ClassVar[dict[str, dict[str, Any]]] = {}

    def do_POST(self) -> None:
        """Return a provider-shaped answer without leaving localhost."""
        size = int(self.headers["Content-Length"])
        request = json.loads(self.rfile.read(size))
        self.requests.append((self.path, request))
        self.headers_seen.append({key.lower(): value for key, value in self.headers.items()})
        model = request.get("model") or self.path.partition("/models/")[2].partition(":")[0]
        if model == "slow":
            time.sleep(0.1)
        if model == "broken":
            self.send_error(500, "broken on purpose")
            return
        response = {} if model == "empty" else self.responses.get(model, _reply(self.path))
        encoded = json.dumps(response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        try:
            self.wfile.write(encoded)
        except BrokenPipeError:
            pass

    def log_message(self, _: str, *args: object) -> None:
        """Keep test output free of HTTP access logs."""


def _reply(path: str) -> dict[str, Any]:
    """Shape the fixture answer like the provider the path belongs to."""
    if path == "/api/chat":
        return {"message": {"content": '{"native": true}'}, "prompt_eval_count": 3, "eval_count": 4}
    if path == "/v1/messages":
        return {"content": [{"type": "text", "text": '{"anthropic"'}, {"type": "text", "text": ": true}"}],
                "usage": {"input_tokens": 5, "output_tokens": 6}}
    if path.endswith(":generateContent"):
        return {"candidates": [{"content": {"role": "model", "parts": [{"text": '{"gemini": true}'}]}}],
                "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 8}}
    return {"choices": [{"message": {"content": '{"compatible": true}'}}], "usage": {"prompt_tokens": 1, "completion_tokens": 2}}


@pytest.fixture
def server() -> Any:
    """Start a local HTTP fixture and stop it after the test."""
    _Server.requests = []
    _Server.headers_seen = []
    _Server.responses = {}
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    thread = Thread(target=httpd.serve_forever)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        thread.join()


def test_http_providers_send_messages_schema_and_usage(server: str) -> None:
    """Both HTTP providers use their intended local endpoint and fields."""
    messages: list[Message] = [{"role": "user", "content": "hello"}]
    compatible = OpenAICompatible(server, "test")
    native = Ollama("test", server, num_ctx=9000)

    assert compatible.complete(messages, schema={"type": "object"}, max_tokens=12, temperature=0.5) == '{"compatible": true}'
    assert native.complete(messages, schema={"type": "object"}, max_tokens=12) == '{"native": true}'
    assert compatible.last_usage == Usage(1, 2)
    assert native.last_usage == Usage(3, 4)
    assert _Server.requests[0][0] == "/chat/completions"
    assert _Server.requests[0][1]["response_format"]["type"] == "json_schema"
    assert _Server.requests[1][1]["think"] is False
    assert _Server.requests[1][1]["options"]["num_ctx"] == 9000


def test_ollama_grows_context_for_the_prompt_and_never_cuts_it(server: str) -> None:
    """Every native request reserves input plus output tokens, or fails before the server sees a too-long prompt."""
    messages: list[Message] = [{"role": "user", "content": "x" * 30_000}]
    model = Ollama("fixture", server, context_limit=20_000)

    with pytest.raises(ModelError, match="above the model limit"):
        model.complete([{"role": "user", "content": "x" * 70_000}], max_tokens=7)
    assert _Server.requests == []

    fitting = Ollama("fixture", server, context_limit=20_000)
    fitting.complete(messages, max_tokens=7)
    sent = _Server.requests[0][1]["options"]["num_ctx"]
    assert sent >= 8192
    assert sent >= estimate_tokens(messages, None) + 7
    assert sent <= 20_000


def test_ollama_refuses_a_model_limit_below_the_minimum_context() -> None:
    """A setting that cannot meet Ollama's minimum request context fails at setup."""
    with pytest.raises(ValueError, match="at least 8192"):
        Ollama("fixture", context_limit=8191)


def test_recorded_provider_replays_and_ask_json_retries(tmp_path: Any) -> None:
    """Recorded answers make JSON checking repeatable without a live model."""
    messages: list[Message] = [{"role": "user", "content": "question"}]
    recording = Recorded(tmp_path / "answers.json", _Answers(["not JSON", "prose {\"ok\": true}"]))

    assert ask_json(recording, messages) == {"ok": True}
    replay = Recorded(tmp_path / "answers.json")
    assert replay.complete(messages) == "not JSON"
    with pytest.raises(ModelError, match="no recorded answer"):
        replay.complete([{"role": "user", "content": "different"}])


class _Answers:
    """A tiny recording source that has a finite sequence of answers."""

    name = "answers"
    last_usage = Usage()

    def __init__(self, answers: list[str]) -> None:
        self.answers = answers

    def complete(self, *_: object, **__: object) -> str:
        """Return the next deliberately chosen fixture answer."""
        return self.answers.pop(0)


def test_command_provider_uses_stdin_and_marks_usage_unknown() -> None:
    """A command provider works without any vendor package."""
    provider = Command([sys.executable, "-c", "import sys; print(sys.stdin.read())"])
    answer = provider.complete([{"role": "user", "content": "hello"}])

    assert answer == "user: hello\n"
    assert provider.last_usage == Usage()
    assert provider.timeout == 120


def test_command_provider_reports_timeout_and_missing_program() -> None:
    """The portable subprocess route turns timeouts and launch failures into useful model errors."""
    slow = Command([sys.executable, "-c", "import time; time.sleep(2)"], timeout=0.01)

    with pytest.raises(ModelTimeout, match="model command timed out"):
        slow.complete([{"role": "user", "content": "wait"}])
    missing = Command(["seams-command-that-does-not-exist"])
    with pytest.raises(ModelError, match="seams-command-that-does-not-exist"):
        missing.complete([{"role": "user", "content": "fail"}])


def test_command_provider_reports_stderr_on_a_nonzero_exit() -> None:
    """A portable child-process failure includes its stderr on every supported operating system."""
    failed = Command([sys.executable, "-c", "import sys; sys.stderr.write('fixture failure'); sys.exit(3)"])

    with pytest.raises(ModelError, match="fixture failure"):
        failed.complete([{"role": "user", "content": "fail"}])


_HTTP_FIXTURES = Path(__file__).parent / "fixtures" / "model_http"
_CONTRACT_RECORDINGS = {
    "openai_compatible": "openai_compatible",
    "ollama": "native_ollama",
    "anthropic": "anthropic",
    "gemini": "gemini",
}


def _recorded_http_fixture(name: str) -> dict[str, Any]:
    """Read one checked-in provider response, never a live service."""
    return json.loads((_HTTP_FIXTURES / f"{name}.json").read_text())


@pytest.mark.parametrize(
    "fixture_name",
    ["ollama", "lm_studio", "llama_cpp", "vllm", "openrouter", "litellm"],
)
def test_openai_compatible_passes_recorded_server_fixtures(fixture_name: str, server: str) -> None:
    """The common chat protocol accepts recordings from each supported compatible server."""
    fixture = _recorded_http_fixture(fixture_name)
    _Server.responses = {fixture["model"]: fixture["response"]}
    provider = OpenAICompatible(server, fixture["model"])

    assert provider.complete([{"role": "user", "content": "fixture"}], max_tokens=7) == fixture["text"]
    assert provider.last_usage == Usage(**fixture["usage"])
    assert _Server.requests == [(
        "/chat/completions",
        {"model": fixture["model"], "messages": [{"role": "user", "content": "fixture"}],
         "max_tokens": 7, "temperature": 0},
    )]


def test_openai_compatible_marks_null_usage_unknown_and_joins_text_parts(server: str) -> None:
    """A compatible server may omit usage with null and return a multipart text answer."""
    _Server.responses = {
        "multipart": {
            "choices": [{"message": {"content": [
                {"type": "text", "text": '{"parts":'}, {"type": "image_url", "image_url": {}},
                {"type": "text", "text": " true}"},
            ]}}],
            "usage": None,
        },
    }
    provider = OpenAICompatible(server, "multipart")

    assert provider.complete([{"role": "user", "content": "fixture"}]) == '{"parts": true}'
    assert provider.last_usage == Usage()


@pytest.mark.parametrize("provider_name", ["openai_compatible", "ollama", "anthropic", "gemini", "command", "recorded"])
def test_builtin_provider_contract(provider_name: str, server: str, tmp_path: Any) -> None:
    """Every built-in accepts the interface contract using only recorded local fixtures."""
    provider = _contract_provider(provider_name, server, tmp_path)
    messages: list[Message] = [{"role": "user", "content": "contract"}]

    answer = provider.complete(messages, schema={"type": "object"}, max_tokens=7, temperature=0.25)

    assert isinstance(answer, str)
    assert provider.last_usage == _expected_usage(provider_name)
    with pytest.raises(ValueError, match="positive whole number"):
        provider.complete(messages, max_tokens=0)


def _contract_provider(name: str, server: str, tmp_path: Any) -> Any:
    """Make each provider point at a deterministic local answer source."""
    recording = _CONTRACT_RECORDINGS.get(name)
    if recording:
        fixture = _recorded_http_fixture(recording)
        _Server.responses = {fixture["model"]: fixture["response"]}
    if name == "openai_compatible":
        return OpenAICompatible(server, "fixture")
    if name == "ollama":
        return Ollama("fixture", server)
    if name == "anthropic":
        return Anthropic("fixture", api_key_env=None, base_url=server)
    if name == "gemini":
        return Gemini("fixture", api_key_env=None, base_url=server)
    if name == "command":
        return Command([sys.executable, "-c", "print('fixture')"])
    messages: list[Message] = [{"role": "user", "content": "contract"}]
    path = tmp_path / "recorded.json"
    source = Recorded(path, _Answers(['{"recorded": true}']))
    source.complete(messages, schema={"type": "object"}, max_tokens=7, temperature=0.25)
    return Recorded(path)


def _expected_usage(name: str) -> Usage:
    """Give the known fixture usage, or unknown where no provider reports it."""
    return {
        "openai_compatible": Usage(1, 2),
        "ollama": Usage(3, 4),
        "anthropic": Usage(5, 6),
        "gemini": Usage(7, 8),
        "command": Usage(),
        "recorded": Usage(),
    }[name]


def test_load_can_wrap_a_recording_provider(tmp_path: Any) -> None:
    """Configuration can record through another provider instead of a live test."""
    model = load(
        {
            "provider": "recorded",
            "path": str(tmp_path / "answers.json"),
            "record_provider": {"provider": "command", "argv": [sys.executable, "-c", "print('answer')"]},
        }
    )

    assert isinstance(model, Recorded)
    assert isinstance(model.provider, Command)


def test_provider_errors_are_named_and_not_retried(server: str) -> None:
    """A timeout and a command failure stop at the provider boundary."""
    http = OpenAICompatible(server, "slow", timeout=0.01)

    with pytest.raises(ModelTimeout):
        http.complete([{"role": "user", "content": "wait"}])
    assert len(_Server.requests) == 1

@pytest.mark.parametrize("provider_name", ["openai_compatible", "ollama", "anthropic", "gemini"])
def test_http_providers_mark_missing_usage_unknown(provider_name: str, server: str, tmp_path: Any) -> None:
    """A valid response without token counts reports unknown counts rather than inventing them."""
    provider = _contract_provider(provider_name, server, tmp_path)
    provider.model = "no-usage"
    if provider_name == "ollama":
        _Server.responses = {"no-usage": {"message": {"content": "answer"}}}
    elif provider_name == "anthropic":
        _Server.responses = {"no-usage": {"content": [{"type": "text", "text": "answer"}]}}
    elif provider_name == "gemini":
        _Server.responses = {
            "no-usage": {"candidates": [{"content": {"parts": [{"text": "answer"}]}}]},
        }
    else:
        _Server.responses = {
            "no-usage": {"choices": [{"message": {"content": "answer"}}]},
        }

    assert provider.complete([{"role": "user", "content": "tokens"}]) == "answer"
    assert provider.last_usage == Usage()


_CHAT: list[Message] = [
    {"role": "system", "content": "be brief"},
    {"role": "user", "content": "question"},
    {"role": "assistant", "content": "bad"},
    {"role": "user", "content": "again"},
    {"role": "user", "content": "the error"},
]


def test_anthropic_sends_a_messages_request_with_the_key_from_the_environment(
    server: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """System text moves to its own field, same-role turns join, and the key goes in x-api-key."""
    monkeypatch.setenv("STUB_ANTHROPIC_KEY", "stub-value")
    model = Anthropic("claude-test", api_key_env="STUB_ANTHROPIC_KEY", base_url=server + "/")

    assert model.complete(_CHAT, max_tokens=9, temperature=0.5) == '{"anthropic": true}'
    path, body = _Server.requests[0]
    headers = _Server.headers_seen[0]
    assert path == "/v1/messages" and model.name == "anthropic:claude-test"
    assert headers["x-api-key"] == "stub-value" and headers["anthropic-version"] == "2023-06-01"
    assert body["system"] == "be brief" and body["max_tokens"] == 9 and body["temperature"] == 0.5
    assert body["messages"] == [
        {"role": "user", "content": "question"}, {"role": "assistant", "content": "bad"},
        {"role": "user", "content": "again\n\nthe error"},
    ]


def test_gemini_sends_a_generate_content_request_with_the_key_from_the_environment(
    server: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gemini gets user and model roles, a system instruction, JSON output and the key in x-goog-api-key."""
    monkeypatch.setenv("STUB_GEMINI_KEY", "stub-value")
    model = Gemini("gemini-test", api_key_env="STUB_GEMINI_KEY", base_url=server)

    assert model.complete(_CHAT, schema={"type": "object"}, max_tokens=9) == '{"gemini": true}'
    path, body = _Server.requests[0]
    assert path == "/v1beta/models/gemini-test:generateContent"
    assert _Server.headers_seen[0]["x-goog-api-key"] == "stub-value"
    assert "key=" not in path
    assert body["systemInstruction"] == {"parts": [{"text": "be brief"}]}
    assert [turn["role"] for turn in body["contents"]] == ["user", "model", "user"]
    assert body["contents"][2]["parts"] == [{"text": "again\n\nthe error"}]
    assert body["generationConfig"] == {"maxOutputTokens": 9, "temperature": 0, "responseMimeType": "application/json"}


@pytest.mark.parametrize("provider", [Anthropic, Gemini])
def test_cloud_providers_stop_before_any_request_when_the_key_is_missing(
    provider: Any, server: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing key names its variable and nothing is sent."""
    monkeypatch.delenv("STUB_MISSING_KEY", raising=False)
    with pytest.raises(ModelError, match="STUB_MISSING_KEY named in api_key_env is not set"):
        provider("x", api_key_env="STUB_MISSING_KEY", base_url=server).complete([{"role": "user", "content": "hi"}])
    assert _Server.requests == []


@pytest.mark.parametrize("provider", [Anthropic, Gemini])
def test_cloud_providers_name_a_failed_request_and_a_bad_answer(provider: Any, server: str) -> None:
    """A refused connection and an answer without text are both model errors, not crashes."""
    hello: list[Message] = [{"role": "user", "content": "hi"}]
    with pytest.raises(ModelError, match="model request failed"):
        provider("broken", api_key_env=None, base_url=server).complete(hello)
    with pytest.raises(ModelError, match="has no text answer"):
        provider("empty", api_key_env=None, base_url=server).complete(hello)
