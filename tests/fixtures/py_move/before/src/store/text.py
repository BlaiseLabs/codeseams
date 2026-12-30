"""Text rules for names."""


def slug(value):
    # Spaces become dashes.
    return value.strip().lower().replace(" ", "-")
