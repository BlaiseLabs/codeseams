"""Public package information for Seams."""

__version__ = "0.1.5"

from pkgutil import extend_path

# Parts of this package live in packages/, each a package of its own. This lets Python find them all.
__path__ = extend_path(__path__, __name__)
