"""Build the till report."""

from shop.money import format_cents
from shop.prices import round_cents, with_tax
from shop.stock import find_item


def report(names):
    """List each item with its price and tax."""
    lines = []
    for name in names:
        price = find_item(name)
        lines.append(f"{name}: {format_cents(round_cents(with_tax(price)))}")
    return "\n".join(lines)
