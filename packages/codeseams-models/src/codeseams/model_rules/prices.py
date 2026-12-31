"""Know what each model costs per token, from the table shipped with Seams or the project's own prices."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any

# List prices in US dollars per million tokens, input then output, written down on SHIPPED_ON. Looked up by the
# exact model id in the model table, and only for the cloud providers below, so a local model of the same name is
# never priced by mistake. A project sets its own prices in [tool.seams.prices] or [prices], which always win.
SHIPPED_ON = "2026-12-19"
CLOUD_PROVIDERS = frozenset({"anthropic", "gemini", "openai_compatible", "openai-compatible"})
SHIPPED: dict[str, tuple[float, float]] = {
    "claude-opus-4-5": (5.0, 25.0),
    "claude-opus-4-1": (15.0, 75.0),
    "claude-opus-4-0": (15.0, 75.0),
    "claude-opus-4-20250514": (15.0, 75.0),
    "claude-sonnet-4-5": (3.0, 15.0),
    "claude-sonnet-4-0": (3.0, 15.0),
    "claude-sonnet-4-20250514": (3.0, 15.0),
    "claude-3-7-sonnet-latest": (3.0, 15.0),
    "claude-haiku-4-5": (1.0, 5.0),
    "claude-3-5-haiku-latest": (0.8, 4.0),
    "claude-3-5-haiku-20241022": (0.8, 4.0),
    "gpt-5": (1.25, 10.0),
    "gpt-5-mini": (0.25, 2.0),
    "gpt-5-nano": (0.05, 0.4),
    "gpt-4.1": (2.0, 8.0),
    "gpt-4.1-mini": (0.4, 1.6),
    "gpt-4.1-nano": (0.1, 0.4),
    "gpt-4o": (2.5, 10.0),
    "gpt-4o-mini": (0.15, 0.6),
    "gemini-2.5-pro": (1.25, 10.0),
    "gemini-2.5-flash": (0.3, 2.5),
    "gemini-2.5-flash-lite": (0.1, 0.4),
    "gemini-2.0-flash": (0.1, 0.4),
}
PRICE_KEYS = ("input_per_mtok", "output_per_mtok")


@dataclass(frozen=True)
class Price:
    """What one model charges, in US dollars per million input and output tokens."""

    input_per_mtok: float
    output_per_mtok: float

    def cost(self, input_tokens: int, output_tokens: int) -> float:
        """Return the cost in US dollars of one call's tokens."""
        return (input_tokens * self.input_per_mtok + output_tokens * self.output_per_mtok) / 1_000_000


def price_for(config: Mapping[str, Any], overrides: Mapping[str, Any] | None = None) -> Price | None:
    """Return the price of the model a model table names, or None when Seams knows none, as for a local model.

    The project's prices win. They are looked up by provider/model first, such as ollama/gemma3:4b, then by the
    model id alone. A command model is named by its program's file name, such as command/my-model. The shipped
    table covers the cloud providers only.
    """
    provider, model = str(config.get("provider", "")), config.get("model") or _program(config)
    if not isinstance(model, str) or not model:
        return None
    for key in (f"{provider}/{model}", model):
        table = (overrides or {}).get(key)
        if isinstance(table, Mapping):
            return Price(float(table["input_per_mtok"]), float(table["output_per_mtok"]))
    shipped = SHIPPED.get(model) if provider in CLOUD_PROVIDERS else None
    return Price(*shipped) if shipped else None


def _program(config: Mapping[str, Any]) -> str | None:
    """Return the file name of a command model's program, the name its usage lines show, or None."""
    argv = config.get("argv")
    return PurePath(str(argv[0])).name if isinstance(argv, list) and argv else None


def check_prices(prices: Any, prefix: str) -> None:
    """Refuse a price table that is not one table per model with two prices of zero or more. Raises ValueError."""
    for model, table in _tables(prices, prefix):
        name = f'[{prefix}."{model}"]'
        extra = sorted(set(table) - set(PRICE_KEYS)) if _is_table(table) else ["(not a table)"]
        if extra:
            raise ValueError(f"{name} must be a table with only {' and '.join(PRICE_KEYS)}, not {extra[0]}")
        for key in PRICE_KEYS:
            if not _price(table.get(key)):
                raise ValueError(f"{name} {key} must be a number of US dollars per million tokens, 0 or more")


def _tables(prices: Any, prefix: str) -> list[tuple[Any, Any]]:
    """Return the model and price table pairs, refusing a [prices] value that is not a table."""
    if not _is_table(prices):
        raise ValueError(f"[{prefix}] must be a table with one table per model")
    return list(prices.items())


def _is_table(value: Any) -> bool:
    """Say whether a settings value is a TOML table."""
    return isinstance(value, Mapping)


def _price(value: Any) -> bool:
    """Say whether a value is a usable price, a number of zero or more."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0
