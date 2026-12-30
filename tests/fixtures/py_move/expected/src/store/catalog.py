"""Everything the store does, in one file."""

# Imports for money and search.
from store.pricing import Item


def receipt(items):
    """Format a receipt, one line per item."""
    lines = [f"{item.name}: {item.with_tax()}" for item in items]
    return "\n".join(lines)


if __name__ == "__main__":
    print(receipt([Item("Tea", "2.50")]))


# Names that moved to other modules. Old imports still find them here.
_MOVED = {
    "Item": "store.pricing",
    "TAX_RATE": "store.pricing",
    "find_item": "store.search",
    "parse_price": "store.pricing",
}


def __getattr__(name):
    """Return a name that moved to another module, so old imports keep working."""
    if name not in _MOVED:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    return getattr(importlib.import_module(_MOVED[name]), name)
