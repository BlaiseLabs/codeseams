"""Speak the Model Context Protocol over stdio, one JSON-RPC message per line, for seams mcp."""

from __future__ import annotations

import json
from typing import Any, TextIO

from codeseams import __version__
from codeseams.model_rules.key_guard import scrub
from codeseams.mcp_tools import TOOLS, ToolError, Tools

PROTOCOL_VERSION = "2025-06-18"
_PARSE_ERROR, _NO_METHOD, _BAD_PARAMS = -32700, -32601, -32602


def serve(tools: Tools, stdin: TextIO, stdout: TextIO, expected: tuple[type[Exception], ...] = ()) -> None:
    """Answer each request on *stdin* until it closes. Notifications get no answer.

    An error a tool can expect, such as a model or baseline error, comes back as a failed tool result.
    """
    for line in stdin:
        if not line.strip():
            continue
        answer = _answer(tools, line, expected)
        if answer is not None:
            stdout.write(scrub(json.dumps(answer)) + "\n")
            stdout.flush()


def _answer(tools: Tools, line: str, expected: tuple[type[Exception], ...]) -> dict[str, Any] | None:
    """Answer one line, or return None for a notification."""
    try:
        request = json.loads(line)
    except ValueError:
        return _error(None, _PARSE_ERROR, "The message is not JSON.")
    if not isinstance(request, dict) or "id" not in request:
        return None
    method, params = request.get("method"), request.get("params") or {}
    if method == "initialize":
        return _reply(request, {"protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
                                "capabilities": {"tools": {}},
                                "serverInfo": {"name": "seams", "version": __version__}})
    if method == "ping":
        return _reply(request, {})
    if method == "tools/list":
        return _reply(request, {"tools": TOOLS})
    if method == "tools/call":
        return _call(tools, request, params, expected)
    return _error(request.get("id"), _NO_METHOD, f"There is no method named {method}.")


def _call(tools: Tools, request: dict, params: dict, expected: tuple[type[Exception], ...]) -> dict[str, Any]:
    """Run one tool and wrap its result. A failure is a tool result marked as an error, with one plain reason."""
    name, arguments = params.get("name"), params.get("arguments") or {}
    if not isinstance(arguments, dict):
        return _error(request.get("id"), _BAD_PARAMS, "The tool arguments must be an object.")
    try:
        result, failed = tools.call(str(name), arguments), False
    except ToolError as error:
        result, failed = {"error": str(error), "models": []}, True
    except expected as error:
        result, failed = {"error": f"{error}", "models": []}, True
    text = json.dumps(result, indent=2, sort_keys=True)
    return _reply(request, {"content": [{"type": "text", "text": text}], "structuredContent": result,
                            "isError": failed})


def _reply(request: dict, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request.get("id"), "result": result}


def _error(ident: object, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}
