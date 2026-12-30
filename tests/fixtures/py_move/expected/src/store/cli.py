"""The command line entry point."""

from . import search
from .catalog import *  # noqa: F403
from .pricing import Item, parse_price


def main():
    """Find tea and price two of it."""
    found = search.find_item([Item("Green tea", "1.00")], "green tea")  # noqa: F405
    return found.name, parse_price("2")  # noqa: F405
