"""Keep the items the shop sells."""

ITEMS = {"tea": 250, "cake": 400, "jam": 325}


def find_item(name):
    """Return the price of an item, or None."""
    return ITEMS.get(name)
