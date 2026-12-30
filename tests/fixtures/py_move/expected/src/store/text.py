"""Text rules for names."""


# Names that moved to other modules. Old imports still find them here.
_MOVED = {
    "slug": "store.search",
}


def __getattr__(name):
    """Return a name that moved to another module, so old imports keep working."""
    if name not in _MOVED:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    return getattr(importlib.import_module(_MOVED[name]), name)
