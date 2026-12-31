"""Pack an npm package, install the tarball into an empty project outside the working tree, offline, and lift it out."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from urllib.parse import unquote

from codeseams.proving.proof_commands import Ran, tail
from codeseams.proving.standalone_env import Clock, InstallFailed

PROJECT_NAME = "seams-standalone-check"
_MISSING = re.compile(r"request to \S+?/((?:@[^/\s]+(?:/|%2[fF]))?[^/\s]+) failed")
_OFFLINE_SIGNS = ("ENOTCACHED", "only-if-cached")
_DROPPED = ("NODE_PATH", "NODE_OPTIONS", "INIT_CWD", "npm_config_local_prefix", "npm_config_prefix",
            "npm_config_workspace", "npm_config_workspaces", "npm_config_include_workspace_root")
_DROPPED_PREFIXES = ("npm_package_", "npm_lifecycle_")
_INSTALL = ("install", "--offline", "--ignore-scripts", "--no-audit", "--no-fund", "--no-package-lock",
            "--no-save", "--loglevel=error")


def node_environment() -> dict[str, str]:
    """Return os.environ without anything that points Node or npm back at the working tree, with npm offline."""
    environment = {key: value for key, value in os.environ.items()
                   if key not in _DROPPED and not key.startswith(_DROPPED_PREFIXES)}
    environment.update({"npm_config_offline": "true", "npm_config_update_notifier": "false",
                        "npm_config_fund": "false", "npm_config_audit": "false"})
    return environment


def install_tarball(scratch: Path, package: Path, npm: str, extras: list[str], clock: Clock) -> Path:
    """Pack *package*, install the tarball and *extras* into an empty project in *scratch*, and return its copy.

    Everything comes from npm's own cache. Nothing is downloaded and no install script runs. The installed copy
    is then moved out of node_modules to `scratch/project/installed/`, byte for byte, so Node will run its
    TypeScript and test runners do not skip it. Its dependencies still resolve from the project's node_modules.
    """
    tarball = _pack(scratch, package, npm, clock)
    project = scratch / "project"
    project.mkdir()
    (project / "package.json").write_text(
        json.dumps({"name": PROJECT_NAME, "version": "0.0.0", "private": True}, indent=2) + "\n", encoding="utf-8")
    _checked(clock.run([npm, *_INSTALL, str(tarball), *extras], project, node_environment()), "npm install")
    name = _manifest(package).get("name", "")
    placed = project / "node_modules" / Path(*str(name).split("/"))
    if not (placed / "package.json").is_file():
        raise InstallFailed(f"npm install finished, but {name} is not in node_modules.")
    installed = project / "installed" / placed.name
    installed.parent.mkdir()
    shutil.move(str(placed), str(installed))
    return installed


def _pack(scratch: Path, package: Path, npm: str, clock: Clock) -> Path:
    """Copy the package outside the tree and pack it there, with a cache of its own, and return the tarball."""
    source = scratch / "source"
    shutil.copytree(package, source, ignore=shutil.ignore_patterns("node_modules", ".git"))
    command = [npm, "pack", "--json", "--ignore-scripts", "--pack-destination", str(scratch), "--cache",
               str(scratch / "pack-cache"), "--loglevel=error"]
    ran = clock.run(command, source, node_environment())
    _checked(ran, "npm pack")
    try:
        filename = json.loads(ran.stdout.decode("utf-8"))[0]["filename"]
    except (ValueError, LookupError, TypeError) as error:
        raise InstallFailed(f"npm pack gave an answer Seams could not read ({error}).") from error
    tarball = scratch / Path(str(filename)).name
    if not tarball.is_file():
        raise InstallFailed("npm pack finished, but made no tarball.")
    return tarball


def _manifest(package: Path) -> dict:
    """Read the package's package.json, or an empty one."""
    try:
        data = json.loads((package / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _checked(ran: Ran, name: str) -> None:
    """Raise InstallFailed with npm's own words when an npm command failed. A cache miss is marked offline."""
    if ran.passed:
        return
    said = (ran.stdout + ran.stderr).decode("utf-8", errors="replace")
    if any(sign in said for sign in _OFFLINE_SIGNS):
        missing = sorted({unquote(found) for found in _MISSING.findall(said)})
        raise InstallFailed(offline_text(missing), offline=True)
    lines = [line for line in said.splitlines() if line.strip() and "complete log" not in line]
    said = " ".join(line.strip() for line in lines[-3:]) or tail(ran)
    raise InstallFailed(f"{name} {ran.outcome()}. {said}".rstrip(". ") + ".")


def offline_text(missing: list[str]) -> str:
    """Say what was not in npm's cache and how to fill it once with the network on."""
    what = ", ".join(missing) if missing else "a package it needs"
    fill = " ".join(missing) if missing else "<package>"
    return (f"npm could not find {what} in its cache, and Seams never downloads during apply. Fill the cache once "
            f"with the network on, for example with npm cache add {fill}, then run seams apply again.")
