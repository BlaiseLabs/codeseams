"""Seed an npm cache with small made-up packages from a throwaway local registry that is shut before any test runs."""

from __future__ import annotations

import base64
import hashlib
import http.server
import io
import json
import os
import subprocess
import tarfile
import threading
from pathlib import Path

# A stand-in for vitest. It loads each test file with Node, counts each file as one test and writes a JUnit report.
FAKE_VITEST = """#!/usr/bin/env node
import { writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const args = process.argv.slice(2);
const output = args.find((arg) => arg.startsWith("--outputFile=")).slice("--outputFile=".length);
const root = args[args.indexOf("--root") + 1];
const files = args.filter((arg, index) => !arg.startsWith("-") && arg !== "run" && args[index - 1] !== "--root");
const cases = [];
for (const file of files) {
  try {
    await import(pathToFileURL(resolve(file)).href);
    cases.push(`<testcase classname="${file}" name="loads"/>`);
  } catch (error) {
    cases.push(`<testcase classname="${file}" name="loads"><failure message="${String(error.message)}"/></testcase>`);
  }
}
writeFileSync(output, `<testsuites>${cases.join("")}</testsuites>`);
process.exit(cases.some((item) => item.includes("<failure")) ? 1 : 0);
"""

# A stand-in for jest. It loads each test file with Node and writes Jest's JSON report.
FAKE_JEST = """#!/usr/bin/env node
import { writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const args = process.argv.slice(2);
const output = args.find((arg) => arg.startsWith("--outputFile=")).slice("--outputFile=".length);
const files = args.slice(args.indexOf("--runTestsByPath") + 1);
const testResults = [];
for (const file of files) {
  const name = resolve(file);
  try {
    await import(pathToFileURL(name).href);
    testResults.push({ name, status: "passed", assertionResults: [{ status: "passed", fullName: "loads" }] });
  } catch (error) {
    testResults.push({ name, status: "failed", assertionResults: [{ status: "failed", fullName: "loads" }] });
  }
}
writeFileSync(output, JSON.stringify({ testResults }));
process.exit(testResults.some((item) => item.status === "failed") ? 1 : 0);
"""

PACKAGES = {
    "tiny-pad": ("1.2.0", {"index.js": "export default function pad(text) {\n  return ` ${text}`;\n}\n"},
                 {"type": "module", "main": "index.js", "exports": {".": "./index.js"}}),
    "date-fns": ("3.6.0", {"index.d.ts": "export type Locale = { code: string };\n", "index.js": "export {};\n"},
                 {"type": "module", "main": "index.js", "types": "index.d.ts"}),
    "vitest": ("2.1.0", {"vitest.mjs": FAKE_VITEST}, {"type": "module", "bin": {"vitest": "vitest.mjs"}}),
    "jest": ("29.7.0", {"bin/jest.mjs": FAKE_JEST}, {"type": "module", "bin": {"jest": "bin/jest.mjs"}}),
}


def _tarball(name: str, version: str, files: dict[str, str], extra: dict) -> bytes:
    """Pack one made-up package the way the registry serves it, under package/."""
    manifest = {"name": name, "version": version, **extra}
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path, text in {"package.json": json.dumps(manifest), **files}.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(f"package/{path}")
            info.size = len(data)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _handler(tarballs: dict[str, bytes]) -> type[http.server.BaseHTTPRequestHandler]:
    """Return a request handler that serves each package's metadata and tarball."""

    class Registry(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            port = self.server.server_address[1]
            name = self.path.lstrip("/").split("/-/")[0].replace("%2f", "/").replace("%2F", "/")
            if name not in PACKAGES:
                self.send_error(404)
                return
            version, _, extra = PACKAGES[name]
            if self.path.endswith(".tgz"):
                body = tarballs[name]
            else:
                integrity = "sha512-" + base64.b64encode(hashlib.sha512(tarballs[name]).digest()).decode()
                dist = {"tarball": f"http://127.0.0.1:{port}/{name}/-/{name}-{version}.tgz", "integrity": integrity}
                body = json.dumps({"name": name, "dist-tags": {"latest": version}, "versions": {
                    version: {"name": name, "version": version, **extra, "dist": dist}}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: object) -> None:
            return

    return Registry


def seed(cache: Path, npm: str, names: tuple[str, ...]) -> str:
    """Fill *cache* with the named made-up packages and return the registry address the cache entries are under.

    The registry is shut before this returns, so later installs can only read the cache.
    """
    tarballs = {name: _tarball(name, *PACKAGES[name]) for name in names}
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _handler(tarballs))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    registry = f"http://127.0.0.1:{server.server_address[1]}/"
    environment = {**os.environ, "npm_config_cache": str(cache), "npm_config_registry": registry,
                   "npm_config_update_notifier": "false", "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
                   "PATH": f"{Path(npm).parent}{os.pathsep}{os.environ.get('PATH', '')}"}
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "npm_config_proxy", "npm_config_https_proxy"):
        environment.pop(key, None)
    try:
        for name in names:
            subprocess.run([npm, "cache", "add", f"{name}@{PACKAGES[name][0]}"], env=environment, check=True,
                           capture_output=True, timeout=120)
    finally:
        server.shutdown()
        server.server_close()
    return registry
