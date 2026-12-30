"""Everything the store does, in one file."""

# Imports for money and search.
import re
from decimal import Decimal

from .text import slug

TAX_RATE = Decimal("0.20")  # changes every April


class Item:
    """One thing the store sells."""

    def __init__(self, name, price):
        self.name = name
        self.price = Decimal(price)

    def with_tax(self):
        # Round to cents at the end only.
        return (self.price * (1 + TAX_RATE)).quantize(Decimal("0.01"))


def find_item(items, query):
    """Return the first item whose slug matches the query."""
    wanted = slug(query)
    return next((item for item in items if slug(item.name) == wanted), None)


def parse_price(text):
    """Read a price like £4.50."""
    match = re.search(r"\d+(\.\d+)?", text)
    return Decimal(match.group(0)) if match else None


def receipt(items):
    """Format a receipt, one line per item."""
    lines = [f"{item.name}: {item.with_tax()}" for item in items]
    return "\n".join(lines)


if __name__ == "__main__":
    print(receipt([Item("Tea", "2.50")]))
