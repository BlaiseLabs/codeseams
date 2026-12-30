"""Format and parse money amounts for display."""

__all__ = ["fmt", "parse"]


def fmt(cents: int) -> str:
    """Show cents as a price."""
    return f"{cents / 100:.2f}"


def parse(text: str) -> int:
    """Read a price back into cents."""
    return round(float(text) * 100)
