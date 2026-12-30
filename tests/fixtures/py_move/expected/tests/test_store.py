"""Behaviour the move must keep."""

import store
import store.pricing
from store import cli, report
from store.pricing import Item, parse_price


def test_tax_and_price():
    assert Item("Tea", "1.00").with_tax() == parse_price("1.20")


def test_public_names():
    assert store.tax_rate == store.pricing.TAX_RATE
    assert store.find_item([store.Item("A b", "1")], "a b").name == "A b"


def test_report_and_cli():
    assert report.daily(["Tea"]) == "Tea: 1.20"
    assert cli.main()[0] == "Green tea"


def test_old_paths_still_work():
    from store.catalog import receipt
    from store.search import find_item
    from store.pricing import TAX_RATE
    from store.search import slug

    assert (TAX_RATE, slug("A B"), receipt([]), find_item([], "x")) == (store.tax_rate, "a-b", "", None)
