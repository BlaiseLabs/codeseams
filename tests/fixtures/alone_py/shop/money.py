"""Write amounts of money."""


def format_cents(cents):
    """Write cents as pounds and pence."""
    return f"£{cents // 100}.{cents % 100:02d}"
