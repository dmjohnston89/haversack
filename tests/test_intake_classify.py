import pytest

from haversack.intake.classify import classify_segment
from haversack.intake.normalize import normalize_segment
from haversack.intake.rules import load_builtin_rules, ruleset_from_rules

ALIAS = {
    "kind": "creator_alias", "name": "alias-example", "pattern": "Example Minis",
    "pattern_type": "exact", "creator": "Example Minis",
}


@pytest.fixture(scope="module")
def rules():
    return ruleset_from_rules(load_builtin_rules() + [ALIAS])


@pytest.mark.parametrize(
    "seg, kind",
    [
        ("Supported", "noise"),
        ("Unsupported STL", "noise"),
        ("Product Thumbnails", "noise"),
        ("32mm", "noise"),
        ("Telegram Downloads", "noise"),
        ("Heroes", "bucket"),
        ("Misc Models", "bucket"),
        ("Heroes STL", "bucket"),
        ("New Models", "bucket"),
        ("2021-03 - Tortles", "release"),
        ("Example Minis", "creator"),
        ("example_minis", "creator"),
        ("Behir", "name"),
        ("Supported Behir", "name"),
    ],
)
def test_classify(rules, seg, kind):
    assert classify_segment(normalize_segment(seg, rules), rules).kind == kind


def test_creator_beats_release(rules):
    n = normalize_segment("2021-03 - Example Minis", rules)
    assert n.date_hint == "2021-03"
    assert classify_segment(n, rules).kind == "creator"


def test_release_beats_noise(rules):
    n = normalize_segment("2021-03 - Supported", rules)
    assert n.date_hint == "2021-03"
    assert classify_segment(n, rules).kind == "release"


def test_alias_pattern_types():
    rs = ruleset_from_rules([
        {"kind": "creator_alias", "name": "p", "pattern": "acme ", "pattern_type": "prefix", "creator": "Acme"},
        {"kind": "creator_alias", "name": "r", "pattern": r"^zed\s*studio$", "pattern_type": "regex", "creator": "Zed"},
    ])
    assert classify_segment(normalize_segment("Acme Dragons", rs), rs).kind == "creator"
    assert classify_segment(normalize_segment("Zed_Studio", rs), rs).kind == "creator"
    assert classify_segment(normalize_segment("Other", rs), rs).kind == "name"


def test_fired_rule_ids_reported_for_every_non_name(rules):
    for seg in ["Supported", "Heroes", "2021-03 - Tortles", "Example Minis", "Telegram Downloads"]:
        c = classify_segment(normalize_segment(seg, rules), rules)
        assert c.kind != "name" and len(c.fired) >= 1, seg
    assert classify_segment(normalize_segment("Behir", rules), rules).fired == ()
