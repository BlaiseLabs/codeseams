"""Make an npm workspace package in a scratch worktree: move the code, write its entry file, shims and manifests."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from codeseams.js_files.js_helper import HelperError, run_helper
from codeseams.js_files.js_paths import alias_settings
from codeseams.packaging.npm_workspace import NpmWorkspaceError, add_npm_member
from codeseams.packaging.package_js_files import index_text, manifest_text, readme_text, shim_text
from codeseams.packaging.package_js_spec import JsSpec, npm_command
from codeseams.packaging.package_make import PackageError
from codeseams.packaging.package_spec import START_VERSION
from codeseams.source_files import JS_SUFFIXES

NPM_LOCK_TIMEOUT = 300
NPM_LOCK_COMMAND = ("install", "--package-lock-only", "--offline", "--ignore-scripts", "--no-audit", "--no-fund")


def make_js_package(work: Path, spec: JsSpec) -> None:
    """Make the package inside *work*. Nothing here publishes, uploads or asks a package registry."""
    rewritten = _rewritten(work, spec)
    _move_code(work, spec)
    for path, text in rewritten.items():
        (work / path).write_bytes(text.encode("utf-8"))
    for old in spec.shims():
        (work / old).parent.mkdir(parents=True, exist_ok=True)
        (work / old).write_text(shim_text(spec, old), encoding="utf-8")
    (work / spec.index_path).write_text(index_text(spec), encoding="utf-8")
    folder = work / spec.folder
    (folder / "package.json").write_text(manifest_text(spec), encoding="utf-8")
    (folder / "README.md").write_text(readme_text(spec), encoding="utf-8")
    _join_workspace(work, spec)
    if spec.lock:
        _lock(work)


def _rewritten(work: Path, spec: JsSpec) -> dict[str, str]:
    """Ask the Node helper for the moved files' text with their imports respelled for the new place."""
    files = [{"path": path, "text": (work / path).read_bytes().decode("utf-8")} for path in spec.files]
    base, aliases = alias_settings(work)
    try:
        answer = run_helper("package_rewrite", {
            "files": files, "known": _tracked(work), "config": {"base": base, "aliases": aliases},
            "moved": {path: spec.new_path(path) for path in spec.files}, "unit": spec.candidate})
    except HelperError as error:
        raise PackageError(f"Making the package stopped ({error}).") from error
    if "problem" in answer:
        raise PackageError(str(answer["problem"]))
    return {str(path): str(text) for path, text in answer.get("files", {}).items()}


def _tracked(work: Path) -> list[str]:
    """Return the JS and TS files git tracks in *work*."""
    patterns = [f"*{suffix}" for suffix in JS_SUFFIXES]
    listed = subprocess.run(["git", "ls-files", "-z", "--", *patterns], cwd=work, capture_output=True, check=True)
    return sorted(path for path in listed.stdout.decode("utf-8").split("\0") if path)


def _move_code(work: Path, spec: JsSpec) -> None:
    """Move the module file, or the whole module folder with its tests and data files, into the package."""
    source = work / spec.candidate
    target = work / (spec.new_path(spec.candidate) if not spec.directory
                     else f"{spec.source}/{spec.candidate.rpartition('/')[2]}")
    if target.exists() or (work / spec.folder).exists():
        raise PackageError(f"{spec.folder} already exists, so the module cannot move there.")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(target))


def _join_workspace(work: Path, spec: JsSpec) -> None:
    """List the package in the root's npm workspaces and depend on it."""
    path = work / "package.json"
    text = path.read_text(encoding="utf-8") if path.is_file() else None
    try:
        path.write_text(add_npm_member(text, spec.folder, spec.dist, START_VERSION, spec.root_name, spec.bundled), encoding="utf-8")
    except NpmWorkspaceError as error:
        raise PackageError(f"{error} The package was not made.") from error


def _lock(work: Path) -> None:
    """Update package-lock.json offline, so it lists the new workspace. No registry is asked."""
    npm = npm_command()
    if npm is None:
        raise PackageError("npm is not installed, so Seams could not update package-lock.json.")
    environment = {**os.environ, "npm_config_offline": "true", "npm_config_update_notifier": "false"}
    try:
        done = subprocess.run([npm, *NPM_LOCK_COMMAND], cwd=work, capture_output=True, encoding="utf-8",
                              timeout=NPM_LOCK_TIMEOUT, check=False, env=environment)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PackageError(f"npm install --offline could not run ({error}).") from error
    if done.returncode != 0:
        said = done.stderr.strip().splitlines()
        raise PackageError(f"npm install --offline could not update package-lock.json. {said[-1] if said else ''}"
                           .rstrip() + " Seams never fetches packages during apply.")
