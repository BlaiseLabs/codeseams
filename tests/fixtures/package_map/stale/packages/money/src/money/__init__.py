"""Format and parse money amounts for display."""

__all__ = ["fmt", "parse", "round_up"]


def fmt(cents: int) -> str:
    """Show cents as a price."""
    return f"{cents / 100:.2f}"


def parse(text: str) -> int:
    """Read a price back into cents."""
    return round(float(text) * 100)


def round_up(cents: int) -> int:
    """Round cents up to the next whole unit."""
    return -(-cents // 100) * 100
