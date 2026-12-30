"""Fake Ollama and LM Studio servers that list models and answer Seams prompts like the fake command model."""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
sys.path.insert(0, str(FIXTURES))
import fake_command_model as fake


class FakeServer(ThreadingHTTPServer):
    """A model server on one loopback address that keeps every request it was sent."""

    daemon_threads = True

    def __init__(self, kind: str, models: list[str] | None, address: tuple[str, int], delay: float = 0,
                 listing: bytes | None = None) -> None:
        super().__init__(address, _Handler)
        self.kind, self.models, self.delay, self.listing = kind, models, delay, listing
        self.seen: list[str] = []
        self.prompts: list[str] = []
        self.authorizations: list[str | None] = []
        self.keys: list[str | None] = []
        self.url = f"http://{address[0]}:{self.server_address[1]}"


class _Handler(BaseHTTPRequestHandler):
    """List the server's models on GET and answer chat requests on POST."""

    def do_GET(self) -> None:
        self.server.seen.append(f"GET {self.path}")
        time.sleep(self.server.delay)
        if self.server.listing is not None:
            self._send(self.server.listing)
            return
        models = self.server.models or []
        if self.server.kind == "ollama" and self.path == "/api/tags":
            self._send(json.dumps({"models": [{"name": name, "model": name} for name in models]}).encode())
        elif self.server.kind == "lmstudio" and self.path == "/v1/models":
            self._send(json.dumps({"object": "list", "data": [{"id": name} for name in models]}).encode())
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        self.server.seen.append(f"POST {self.path}")
        self.server.authorizations.append(self.headers.get("Authorization"))
        self.server.keys.append(self.headers.get("x-api-key") or self.headers.get("x-goog-api-key"))
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.server.kind == "reject":  # A careless server that turns the key down and echoes every header.
            self._send(json.dumps({"error": "invalid key", "headers": dict(self.headers.items())}).encode(), 401)
            return
        prompt = _prompt(request)
        self.server.prompts.append(prompt)
        text = fake.plan_answer(prompt, 1000000) if "\nDEFINITIONS\n" in prompt else fake.guess_answer(prompt)
        self._send(json.dumps(_reply(self.path, text)).encode())

    def _send(self, body: bytes, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_: object) -> None:
        return


def _prompt(request: dict) -> str:
    """Join the text of a chat request in the OpenAI, Ollama, Anthropic or Gemini shape."""
    if "contents" in request:
        parts = [part["text"] for item in request["contents"] for part in item["parts"]]
        system = request.get("systemInstruction", {}).get("parts", [])
        return "\n\n".join([part["text"] for part in system] + parts)
    texts = [message["content"] for message in request["messages"]]
    return "\n\n".join(([request["system"]] if "system" in request else []) + texts)


def _reply(path: str, text: str) -> dict:
    """Answer in the shape the endpoint at *path* speaks."""
    if path == "/api/chat":
        return {"message": {"content": text}, "prompt_eval_count": 10, "eval_count": 5}
    if path == "/v1/messages":
        return {"content": [{"type": "text", "text": text}], "usage": {"input_tokens": 10, "output_tokens": 5}}
    if path.endswith(":generateContent"):
        return {"candidates": [{"content": {"parts": [{"text": text}]}}],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5}}
    return {"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


@contextmanager
def fake_server(kind: str, models: list[str] | None = None, host: str = "127.0.0.1", port: int = 0,
                delay: float = 0, listing: bytes | None = None) -> Iterator[FakeServer]:
    """Serve a fake model server on a thread until the block ends."""
    server = FakeServer(kind, models, (host, port), delay, listing)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def free_port() -> int:
    """Return a loopback port nothing listens on."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def port_is_free(port: int) -> bool:
    """Say whether nothing on this machine listens on a loopback port, such as a real Ollama on 11434."""
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True
