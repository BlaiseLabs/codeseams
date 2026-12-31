"""Build the npm packages. Each platform package holds a small ready-made Python with the Seams core beside it.

`npx -y codeseams` then needs only Node. The Pythons are the python-build-standalone ones uv installs, pinned by
checksum, so one machine builds every platform. The parts Seams never uses, such as tkinter and pip, are left out.
Usage: python scripts/build_npm.py [--target linux-x64] [--force]. It needs uv, and it never publishes anything.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NPM = ROOT / "npm"
PYTHON, RELEASE = "3.12.16", "20261215"
DOWNLOADS = "https://github.com/astral-sh/python-build-standalone/releases/download"
# Our name for a platform, the Python build's name for it, that build's sha256 and uv's name for it.
BUILDS = {
    "darwin-arm64": ("aarch64-apple-darwin", "608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255", "aarch64-apple-darwin"),
    "linux-arm64": ("aarch64-unknown-linux-gnu", "377068f63325422b75679c9c1b3f9a73d5630ea545b289cfe4bc6b969dfd1c20", "aarch64-manylinux_2_28"),
    "linux-x64": ("x86_64-unknown-linux-gnu", "482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad", "x86_64-manylinux_2_28"),
    "win32-x64": ("x86_64-pc-windows-msvc", "51ce1061f62891598a63d3adefd55d4e6381ac82f2d2dbc7fe352511789831da", "x86_64-pc-windows-msvc"),
}
TARGETS = tuple(BUILDS)
_SYSTEMS = {"Darwin": "darwin", "Linux": "linux", "Windows": "win32"}
_MACHINES = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}
_STAMP = ".build-digest"
_UNUSED = {"tkinter", "idlelib", "ensurepip", "turtledemo", "lib2to3", "pydoc_data", "test", "tests", "__pycache__", "site-packages"}
_UNUSED_STARTS = ("libpython", "libtcl", "libtk", "tcl8", "tcl9", "tk8", "tk9", "itcl4", "thread2", "thread3", "pkgconfig", "_tkinter",
                  "config-3", "_test", "_ctypes_test", "xxlimited", "libncurses", "pythonw")
# Starts the core as the npm build. The certificate line is for Linux systems that keep theirs where Red Hat does.
_START = '''"""Start Seams from the npm package."""
import os
import sys

sys.frozen = True
RED_HAT = "/etc/pki/tls/certs/ca-bundle.crt"
if sys.platform == "linux" and not os.path.exists("/etc/ssl/certs/ca-certificates.crt") and os.path.exists(RED_HAT):
    os.environ.setdefault("SSL_CERT_FILE", RED_HAT)
from codeseams.cli import run

sys.exit(run())
'''


def current_target() -> str:
    """Return the npm platform name of this machine, such as linux-x64."""
    system = _SYSTEMS.get(platform.system(), platform.system().lower())
    return f"{system}-{_MACHINES.get(platform.machine().lower(), platform.machine().lower())}"


def executable_path(target: str) -> Path:
    """Return the program the npm launcher starts. It is the bundled Python under the name people see in a process list."""
    runtime = NPM / "platforms" / target / "runtime"
    return runtime / "seams.exe" if target.startswith("win32") else runtime / "bin" / "seams"


def source_digest() -> str:
    """Hash everything that goes into a build, so an unchanged tree reuses the last one."""
    digest = hashlib.sha256()
    for path in [*sorted((ROOT / "src" / "codeseams").rglob("*.py")), *sorted((ROOT / "packages").rglob("*.py")), ROOT / "pyproject.toml", ROOT / "uv.lock", Path(__file__).resolve()]:
        digest.update(path.relative_to(ROOT).as_posix().encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()


def build(target: str | None = None, force: bool = False) -> Path:
    """Build the platform package for *target*, copy in the JS helper, and return the program it starts."""
    target = target or current_target()
    program, digest = executable_path(target), source_digest()
    folder = NPM / "platforms" / target
    copy_helper()
    if not force and program.is_file() and (folder / _STAMP).is_file() and (folder / _STAMP).read_text().strip() == digest:
        return program
    with tempfile.TemporaryDirectory(prefix="seams-build-") as work:
        runtime = _python(Path(work), target)
        packages = runtime / ("Lib" if target.startswith("win32") else "lib/python3.12") / "site-packages"
        _install(Path(work), packages, target)
        (runtime / "start.py").write_text(_START)
        _compile(runtime)
        shutil.rmtree(folder / "runtime", ignore_errors=True)
        shutil.copytree(runtime, folder / "runtime")
    shutil.copy2(ROOT / "LICENSE", folder / "LICENSE")
    (folder / _STAMP).write_text(digest + "\n")
    return program


def _python(work: Path, target: str) -> Path:
    """Unpack the ready-made Python, drop what Seams never uses and name the program seams."""
    name, checksum, _ = BUILDS[target]
    with tarfile.open(_download(f"cpython-{PYTHON}+{RELEASE}-{name}-install_only_stripped.tar.gz", checksum)) as archive:
        archive.extractall(work, filter="data")
    runtime, windows = work / "python", target.startswith("win32")
    for unused in ("include", "share", "libs", "Scripts", "tcl"):
        shutil.rmtree(runtime / unused, ignore_errors=True)
    (runtime / "python.exe" if windows else runtime / "bin" / "python3.12").rename(
        runtime / "seams.exe" if windows else runtime / "seams.keep")
    if not windows:
        shutil.rmtree(runtime / "bin")
        (runtime / "bin").mkdir()
        (runtime / "seams.keep").rename(runtime / "bin" / "seams")
    for path in sorted(runtime.rglob("*"), key=lambda item: -len(item.parts)):
        if path.is_symlink():
            path.unlink()  # npm leaves links out of a package
        elif path.name in _UNUSED or path.name.startswith(_UNUSED_STARTS):
            shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)
    return runtime


def _download(name: str, checksum: str) -> Path:
    """Fetch a file once, and use it only when its checksum is the pinned one."""
    kept = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "seams-build" / name
    if not kept.is_file():
        kept.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(f"{DOWNLOADS}/{RELEASE}/{name.replace('+', '%2B')}") as answer:
            kept.write_bytes(answer.read())
    if hashlib.sha256(kept.read_bytes()).hexdigest() != checksum:
        raise SystemExit(f"{kept} does not have the checksum this script expects. Delete it and look into why.")
    return kept


def _install(work: Path, packages: Path, target: str) -> None:
    """Put Seams and the locked versions of what it needs beside the Python, as ready-made files for *target*."""
    needs, wheels = work / "needs.txt", work / "wheels"
    _run("uv", "export", "--quiet", "--frozen", "--no-dev", "--no-emit-project", "-o", str(needs))
    _run("uv", "build", "--quiet", "--wheel", "--out-dir", str(wheels))
    common = ("uv", "pip", "install", "--quiet", "--target", str(packages), "--python-platform", BUILDS[target][2],
              "--python-version", "3.12", "--only-binary", ":all:")
    _run(*common, "--require-hashes", "-r", str(needs))
    _run(*common, "--no-deps", str(next(wheels.glob("*.whl"))))
    shutil.rmtree(packages / "bin", ignore_errors=True)
    shutil.rmtree(packages / "codeseams" / "js")  # the main npm package brings the helper
    for note in packages.glob("*.dist-info/direct_url.json"):
        note.unlink()  # it names a folder on the machine that built this
    for unused in packages.rglob("tests"):
        shutil.rmtree(unused)


def _compile(runtime: Path) -> None:
    """Compile the Python files ahead of time, as npm resets file dates and a normal cache would be thrown away."""
    ours = _python_here()
    subprocess.run([ours, "-m", "compileall", "-q", "-j", "0", "-s", str(runtime), "--invalidation-mode", "unchecked-hash", str(runtime)],
                   check=True)


def _python_here() -> str:
    """Return a Python of the bundled version, since a compiled file only fits the version that made it."""
    found = subprocess.run(["uv", "python", "find", "3.12"], capture_output=True, text=True, check=False).stdout.strip()
    if not found:
        raise SystemExit("Building needs Python 3.12. Run uv python install 3.12.")
    return found


def _run(*command: str) -> None:
    subprocess.run(command, cwd=ROOT, check=True)


def copy_helper() -> Path:
    """Copy the Node helper's files and the licence into the npm package, which runs them with the user's Node."""
    helper = NPM / "helper"
    shutil.rmtree(helper, ignore_errors=True)
    helper.mkdir(parents=True)
    for script in sorted((ROOT / "js").glob("*.mjs")):
        shutil.copy2(script, helper / script.name)
    shutil.copy2(ROOT / "LICENSE", NPM / "LICENSE")
    return helper


def main(arguments: list[str] | None = None) -> int:
    """Build the platforms asked for, every one by default, and print the program each package starts."""
    parser = argparse.ArgumentParser(description="Build the npm packages.")
    parser.add_argument("--target", choices=TARGETS, default=None, help="Platform to build (default all of them).")
    parser.add_argument("--force", action="store_true", help="Build even when nothing changed.")
    options = parser.parse_args(arguments)
    for target in [options.target] if options.target else TARGETS:
        print(build(target, options.force))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
