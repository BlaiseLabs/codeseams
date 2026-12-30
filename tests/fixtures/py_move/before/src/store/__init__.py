"""A small store."""

from .catalog import Item, find_item  # the public names
from .catalog import TAX_RATE as tax_rate

__all__ = ["Item", "find_item", "tax_rate"]
