"""Seed a fresh, writable uv cache from the user's uv cache, so tests run uv offline and never use the network."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

BUILD_PACKAGES = ("hatchling", "packaging", "pathspec", "pluggy", "trove-classifiers", "tomlkit", "editables", "tomli")
TEST_PACKAGES = ("pytest", "iniconfig", "pygments", "exceptiongroup", "colorama")
# Packages a test may not do without. The others are only needed on some Pythons or systems.
NEEDED = ("hatchling", "packaging", "pathspec", "pluggy", "trove-classifiers", "pytest", "iniconfig")


def seed(target: Path, names: tuple[str, ...]) -> str:
    """Copy *names* into a new cache at *target*. Return an empty string, or why it cannot be done."""
    uv = shutil.which("uv")
    if uv is None:
        return "uv is not installed"
    environment = {key: value for key, value in os.environ.items() if key != "UV_CACHE_DIR"}
    source = Path(subprocess.run([uv, "cache", "dir"], capture_output=True, encoding="utf-8", env=environment,
                                 check=False).stdout.strip())
    for name in names:
        if name in NEEDED and not _cached(source, name):
            return f"the local uv cache has no {name}, so uv cannot install offline"
    target.mkdir(parents=True, exist_ok=True)
    for name in names:
        copy_cached(source, target, name)
    return ""


def _cached(source: Path, name: str) -> bool:
    """Say whether the uv cache has a package's index entry and wheels."""
    return (source / "wheels-v7" / "pypi" / name).is_dir() and (source / "simple-v27/pypi" / f"{name}.rkyv").is_file()


def copy_cached(source: Path, target: Path, name: str) -> None:
    """Copy one package's index entry, wheel entries and unpacked archives between uv caches."""
    wheels = source / "wheels-v7" / "pypi" / name
    if not _cached(source, name):
        return
    (target / "simple-v27" / "pypi").mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / "simple-v27" / "pypi" / f"{name}.rkyv", target / "simple-v27" / "pypi")
    shutil.copytree(wheels, target / "wheels-v7" / "pypi" / name, symlinks=True, dirs_exist_ok=True)
    for entry in wheels.iterdir():
        if entry.is_symlink():
            archive = Path(os.readlink(entry)).name
            if not (target / "archive-v0" / archive).exists():
                shutil.copytree(source / "archive-v0" / archive, target / "archive-v0" / archive, symlinks=True)
