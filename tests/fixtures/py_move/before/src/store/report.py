"""The daily report."""

import store.catalog
from store.catalog import Item as Product, receipt


def daily(names):
    """Price each named item at one pound and format the receipt."""
    items = [Product(name, store.catalog.parse_price("£1.00")) for name in names]
    return receipt(items)
