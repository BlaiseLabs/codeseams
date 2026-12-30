"""Work out prices with tax."""

TAX_RATE = 20


def with_tax(cents):
    """Add tax to a price in cents."""
    return cents + cents * TAX_RATE // 100


def round_cents(value):
    """Round a price to whole cents."""
    return int(value + 0.5)
