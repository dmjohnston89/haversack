import pytest

from haversack.intake.normalize import NormSeg, normalize_segment
from haversack.intake.rules import load_builtin_rules, ruleset_from_rules


@pytest.fixture(scope="module")
def rules():
    return ruleset_from_rules(load_builtin_rules())


@pytest.mark.parametrize(
    "seg, display",
    [
        ("Behir (2)", "Behir"),
        ("Dragon_(0)", "Dragon"),
        ("Tower - Copy", "Tower"),
        ("Sandworm - 6544268", "Sandworm"),
        ("Pack.zip", "Pack"),
        ("Pack_7z", "Pack"),
        ("Ogre%20Chief+v2", "Ogre Chief v2"),
        ("Goblin_Archer", "Goblin_Archer"),
        ("Pack (2).zip", "Pack"),
        ("myairbridge-Orc Pack", "Orc Pack"),
        ("C++ Bust", "C++ Bust"),
        ("C++ 50% Off", "C++ 50% Off"),
        ("Orc%2BMage", "Orc+Mage"),
        ("Warhammer - 40000", "Warhammer - 40000"),
        ("Dragon - 20210315", "Dragon - 20210315"),
        ("Dragon - 19991231", "Dragon - 19991231"),
    ],
)
def test_normalize_strips_copies_and_ids(rules, seg, display):
    assert normalize_segment(seg, rules).display == display


def test_normalize_key_is_lowercase_collapsed(rules):
    n = normalize_segment("Goblin_Archer-Elite.v2", rules)
    assert n.key == "goblin archer elite v2"


@pytest.mark.parametrize(
    "seg, date, display",
    [
        ("2021-03 - Tortles", "2021-03", "Tortles"),
        ("22.05 - Goblins", "2022-05", "Goblins"),
        ("Month36_June2020_Knights", "2020-06", "Knights"),
        ("Tortles", None, "Tortles"),
    ],
)
def test_normalize_date_hints(rules, seg, date, display):
    n = normalize_segment(seg, rules)
    assert n.date_hint == date
    assert n.display == display


def test_normalize_records_fired_rules(rules):
    assert normalize_segment("Behir", rules).fired == ()
    n = normalize_segment("Behir (2)", rules)
    assert isinstance(n, NormSeg) and len(n.fired) >= 1
    assert normalize_segment("2021-03 - Tortles", rules).fired
