"""Behaviour the plan and the move must keep."""

import pytest
import tangle
from tangle import core
from tangle.core import catalogue_report, check_rules, emit_round_trip, emit_summary, parse_block

RULES = "Ana : brave kind\nBo : calm  # a comment\n\n!Cy : loud quiet\nAna : calm\n"


def test_parse_and_emit():
    rules = parse_block(RULES.replace("!", ""))
    assert rules == {"Ana": ["brave", "kind", "calm"], "Bo": ["calm"], "Cy": ["loud", "quiet"]}
    assert tangle.emit_block(rules).splitlines()[0] == "Ana : brave kind calm"
    assert emit_round_trip("Bo : calm\nAna : kind") == "Ana : kind\nBo : calm"


def test_dealbreakers_and_merge():
    found = core.parse_dealbreakers(RULES)
    assert found == {"Cy": ["loud", "quiet"]}
    assert core.merge_rules({"A": ["calm"]}, {"A": ["calm", "kind"]}) == {"A": ["calm", "kind"]}


def test_summary_and_catalogue():
    rules = parse_block("A : calm kind\nB : calm")
    assert emit_summary(rules) == "2 rules. calm x2, kind x1"
    assert catalogue_report(rules).splitlines()[1] == "calm keeps steady (2 rules)"
    assert core.describe_trait("odd") == "odd is not a known trait"


def test_problems_and_plugins():
    assert check_rules("A : calm\nB : odd\nC calm") == [
        "line 2: unknown traits ['odd'] in \"B\"", "line 3: rule has no :: 'C calm'"]
    assert core.load_plugin_traits(["bold : takes risks", "", "# note"]) == {"bold": "takes risks"}
    with pytest.raises(ValueError):
        core.load_plugin_traits(["12 : number"])
    assert core.is_name("Ana") and not core.is_name("calm") and core.is_number("7")
    assert (core.PACKAGE_NAME, tangle.__version__) == ("tangle", "1.0.0")
