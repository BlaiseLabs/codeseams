"""Discover model providers published through the public entry-point group."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import EntryPoint, entry_points
from typing import Any

from .api import PROVIDER_API_VERSION, validate_provider_declarations

BUILT_IN_POINTS = {
    "openai_compatible": "codeseams.models.openai_compatible:OpenAICompatible",
    "ollama": "codeseams.models.ollama:Ollama",
    "anthropic": "codeseams.models.anthropic_api:Anthropic",
    "gemini": "codeseams.models.gemini_api:Gemini",
    "command": "codeseams.models.command:Command",
    "recorded": "codeseams.models.recorded:Recorded",
}
PROVIDER_ALIASES = {
    # Kept for existing settings and documentation written before providers
    # became entry points.  The canonical entry point remains the only one
    # shown by `seams models list`.
    "openai-compatible": "openai_compatible",
}


def canonical_name(name: str) -> str:
    """Return the entry-point name for a supported legacy provider spelling."""
    return PROVIDER_ALIASES.get(name, name)


@dataclass(frozen=True)
class Provider:
    """One discovered provider, including an error that did not stop discovery."""

    name: str
    point: EntryPoint
    factory: Any | None = None
    error: str | None = None

    @property
    def source(self) -> str:
        """Name the entry point in errors without depending on distribution metadata."""
        return f"{self.point.name} ({getattr(self.point, 'value', 'unknown')})"


def providers() -> list[Provider]:
    """Load every provider independently so one broken plug-in does not hide the rest."""
    found: list[Provider] = []
    points = list(entry_points(group="seams.models"))
    if not points:  # Source-tree tests have no installed distribution metadata.
        points = [EntryPoint(name, value, "seams.models") for name, value in BUILT_IN_POINTS.items()]
    for point in points:
        try:
            factory = point.load()
            default = PROVIDER_API_VERSION if str(getattr(point, "value", "")).startswith("codeseams.") else None
            version = getattr(factory, "SEAMS_PROVIDER_API", default)
            if version != PROVIDER_API_VERSION:
                raise ValueError(f"targets interface {version!r}, Seams provides {PROVIDER_API_VERSION}")
            validate_provider_declarations(point.name, factory)
            found.append(Provider(point.name, point, factory))
        except Exception as error:  # noqa: BLE001 - third-party import failures have arbitrary exception types.
            found.append(Provider(point.name, point, error=str(error)))
    return found


def provider(name: str) -> Provider:
    """Return one usable provider or explain why this name cannot be used."""
    name = canonical_name(name)
    matches = [item for item in providers() if item.name == name]
    if len(matches) > 1:
        raise ValueError(f"Two model providers are named {name!r}: {matches[0].source}; {matches[1].source}.")
    if not matches:
        raise ValueError(f"no model provider called {name!r}")
    found = matches[0]
    if found.error:
        raise ValueError(f"could not load model provider {name!r}: {found.error}")
    return found
