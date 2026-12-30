"""The daily report."""

import store.pricing
from store.catalog import receipt
from store.pricing import Item as Product


def daily(names):
    """Price each named item at one pound and format the receipt."""
    items = [Product(name, store.pricing.parse_price("£1.00")) for name in names]
    return receipt(items)
