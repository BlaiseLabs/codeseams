"""Finds items by their name."""


def find_item(items, query):
    """Return the first item whose slug matches the query."""
    wanted = slug(query)
    return next((item for item in items if slug(item.name) == wanted), None)


def slug(value):
    # Spaces become dashes.
    return value.strip().lower().replace(" ", "-")
