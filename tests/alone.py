"""Run Seams the way each install runs on a machine with one language, and log the programs and requests it makes.

A local npm registry serves the npm package, an HTTP proxy logs any other request, and an LD_PRELOAD library logs
every program the run starts. Nothing here reaches the internet.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NPM = ROOT / "npm"
TS_MORPH_TREE = ROOT / "js" / "node_modules"
EXEC_LOG_SOURCE = Path(__file__).parent / "fixtures" / "exec_log.c"
# The programs each install must never start, by file name.
PYTHON_PROGRAMS = re.compile(r"^(python[0-9.]*|pip[0-9.]*|uvx?|py)(\.exe)?$")
NODE_PROGRAMS = re.compile(r"^(node|nodejs|npm|npx|deno|corepack)(\.exe)?$")
# The other language's registries and download hosts.
PYTHON_HOSTS = ("pypi.org", "files.pythonhosted.org", "astral.sh", "github.com/astral-sh")
NPM_HOSTS = ("registry.npmjs.org", "registry.yarnpkg.com", "nodejs.org", "npmjs.com")


def compile_exec_log(target: Path) -> str:
    """Build the exec logger into *target*. Return an empty string, or why it cannot be built here."""
    compiler = shutil.which("gcc") or shutil.which("cc")
    if compiler is None or os.uname().sysname != "Linux":
        return "the exec log needs Linux and a C compiler"
    result = subprocess.run([compiler, "-shared", "-fPIC", "-O2", "-o", str(target), str(EXEC_LOG_SOURCE), "-ldl"],
                            capture_output=True, encoding="utf-8", check=False)
    return "" if result.returncode == 0 else f"the exec log did not build: {result.stderr.strip()[:300]}"


def started(log: Path) -> list[list[str]]:
    """Return every program the logged run started, as its path and arguments."""
    if not log.is_file():
        return []
    return [line.split("\t") for line in log.read_text(encoding="utf-8", errors="replace").splitlines() if line]


def runtimes_started(programs: list[list[str]], pattern: re.Pattern[str]) -> list[str]:
    """Return the logged programs whose file name matches *pattern*."""
    return [" ".join(item) for item in programs if pattern.match(Path(item[0]).name)]


class _Recorder(http.server.ThreadingHTTPServer):
    """An HTTP server on localhost that keeps a list of what it was asked for."""

    daemon_threads = True

    def __init__(self, handler: type[http.server.BaseHTTPRequestHandler]) -> None:
        super().__init__(("127.0.0.1", 0), handler)
        self.seen: list[str] = []
        self.url = f"http://127.0.0.1:{self.server_address[1]}"


@contextmanager
def serving(server: _Recorder) -> Iterator[_Recorder]:
    """Serve on a thread until the block ends."""
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


class _Quiet(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_: object) -> None:
        return


class _ProxyHandler(_Quiet):
    """Log each proxied request by host and refuse it, so nothing leaves the machine."""

    def _refuse(self) -> None:
        self.server.seen.append(f"{self.command} {self.path}")
        self.send_error(502, "This test machine has no internet.")

    do_CONNECT = do_GET = do_POST = do_HEAD = do_PUT = _refuse


def logging_proxy() -> _Recorder:
    """Return a proxy that logs and refuses every request."""
    return _Recorder(_ProxyHandler)


@dataclass
class NpmPackage:
    """One package the local registry serves: its manifest and its tarball."""

    manifest: dict
    tarball: bytes = field(repr=False)


class _RegistryHandler(_Quiet):
    """Serve package documents and tarballs the way the npm registry does."""

    def do_GET(self) -> None:
        self.server.seen.append(self.path)
        packages: dict[str, NpmPackage] = self.server.packages
        if self.path.startswith("/-/tarball/"):
            body = self.server.tarballs.get(self.path.rsplit("/", 1)[1])
        else:
            name = self.path.lstrip("/").replace("%2f", "/").replace("%2F", "/")
            body = _document(packages[name], self.server.url) if name in packages else None
        if body is None:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _document(package: NpmPackage, url: str) -> bytes:
    """Write the registry document of one package with one version."""
    manifest, sha = package.manifest, hashlib.sha256(package.tarball).hexdigest()
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(package.tarball).digest()).decode()
    version = {**manifest, "dist": {"tarball": f"{url}/-/tarball/{sha}.tgz", "integrity": integrity}}
    document = {"name": manifest["name"], "dist-tags": {"latest": manifest["version"]},
                "versions": {manifest["version"]: version}}
    return json.dumps(document).encode("utf-8")


def npm_registry(packages: dict[str, NpmPackage]) -> _Recorder:
    """Return a registry serving *packages*, logging every path asked for."""
    server = _Recorder(_RegistryHandler)
    server.packages = packages
    server.tarballs = {f"{hashlib.sha256(item.tarball).hexdigest()}.tgz": item.tarball for item in packages.values()}
    return server


def pack_folder(folder: Path) -> NpmPackage:
    """Pack an installed package folder the way the registry serves it, under package/."""
    manifest = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    manifest = {key: value for key, value in manifest.items() if not key.startswith("_")}
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz", compresslevel=1) as archive:
        for path in sorted(folder.rglob("*")):
            if path.is_file() and "node_modules" not in path.relative_to(folder).parts:
                archive.add(path, f"package/{path.relative_to(folder).as_posix()}")
    return NpmPackage(manifest, buffer.getvalue())


def npm_pack(folder: Path, npm: str, environment: dict[str, str], work: Path) -> NpmPackage:
    """Pack a package folder with npm itself, so the tarball holds what a publish would hold."""
    work.mkdir(parents=True, exist_ok=True)
    result = subprocess.run([npm, "pack", "--json", "--pack-destination", str(work)], cwd=folder, env=environment,
                            capture_output=True, encoding="utf-8", check=True, timeout=300)
    name = json.loads(result.stdout)[0]["filename"]
    tarball = (work / name).read_bytes()
    manifest = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    return NpmPackage(manifest, tarball)


def seams_packages(npm: str, environment: dict[str, str], work: Path, target: str) -> dict[str, NpmPackage]:
    """Return codeseams, its platform packages and ts-morph with its dependencies, ready for the registry.

    Only *target* has a real executable. The other platform packages carry their manifest alone, as npm reads
    their os and cpu fields and then skips them.
    """
    packages = {"codeseams": npm_pack(NPM, npm, environment, work)}
    for folder in sorted((NPM / "platforms").iterdir()):
        if folder.name == target:
            package = npm_pack(folder, npm, environment, work)
        else:
            package = NpmPackage(json.loads((folder / "package.json").read_text(encoding="utf-8")), b"")
        packages[package.manifest["name"]] = package
    for folder in _installed_folders(TS_MORPH_TREE):
        package = pack_folder(folder)
        packages.setdefault(package.manifest["name"], package)
    return packages


def _installed_folders(node_modules: Path) -> list[Path]:
    """Return the package folders in a flat node_modules, scoped ones included."""
    folders = []
    for entry in sorted(node_modules.iterdir()):
        inside = sorted(entry.iterdir()) if entry.name.startswith("@") else [entry]
        folders.extend(folder for folder in inside if (folder / "package.json").is_file())
    return folders


def sandbox_bin(folder: Path, programs: dict[str, str]) -> Path:
    """Make a folder holding links to only the named programs, for a PATH with nothing else on it."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, target in programs.items():
        (folder / name).symlink_to(target)
    return folder


def tree_state(root: Path) -> dict[str, bytes]:
    """Return every file under *root* with its bytes, git's own files included, to show nothing changed."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}
