"""Prices items with tax."""

import re
from decimal import Decimal


TAX_RATE = Decimal("0.20")  # changes every April


class Item:
    """One thing the store sells."""

    def __init__(self, name, price):
        self.name = name
        self.price = Decimal(price)

    def with_tax(self):
        # Round to cents at the end only.
        return (self.price * (1 + TAX_RATE)).quantize(Decimal("0.01"))


def parse_price(text):
    """Read a price like £4.50."""
    match = re.search(r"\d+(\.\d+)?", text)
    return Decimal(match.group(0)) if match else None
