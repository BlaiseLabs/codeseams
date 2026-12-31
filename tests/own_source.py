"""Find Seams' own source files wherever they live, so a check on them cannot pass by looking at nothing."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def source_files(pattern: str = "*.py") -> list[Path]:
    """Return the matching files of the main package and of every package it carries. Finding none is a failure."""
    folders = [ROOT / "src" / "codeseams", *sorted((ROOT / "packages").glob("*/src/codeseams"))]
    found = sorted(path for folder in folders for path in folder.rglob(pattern) if "__pycache__" not in path.parts)
    assert found, f"No source file matches {pattern}."
    return found


def source_file(name: str) -> Path:
    """Return the one source file with this name."""
    found = source_files(f"{name}.py")
    assert len(found) == 1, found
    return found[0]
