"""The command line entry point."""

from . import catalog
from .catalog import *  # noqa: F403


def main():
    """Find tea and price two of it."""
    found = catalog.find_item([Item("Green tea", "1.00")], "green tea")  # noqa: F405
    return found.name, parse_price("2")  # noqa: F405
