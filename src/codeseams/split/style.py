"""Formatting choices used while writing split Python files."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Style:
    """The small, immutable set of project-specific output choices."""

    width: int = 88
    self_from: str = "typing"
