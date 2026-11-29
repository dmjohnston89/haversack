from pathlib import Path

import pytest

from haversack.intake.classify import classify_segment
from haversack.intake.normalize import normalize_segment
from haversack.intake.rules import load_builtin_rules, ruleset_from_rules
from haversack.intake.tokens import detect_tokens, model_stem


@pytest.fixture(scope="module")
def rules():
    return ruleset_from_rules(load_builtin_rules())


@pytest.mark.parametrize(
    "name, support, scale, edition, part, version, fmt",
    [
        ("STL_Behir_Body_v02_Supported.stl", "presupported", None, None, "body", "v02", "stl"),
        ("Ogre 32mm unsupported.3mf", "unsupported", 32, None, None, None, "3mf"),
        ("Ogre bust.stl", None, None, "bust", None, None, "stl"),
        ("Ogre.stl", None, None, None, None, None, "stl"),
        ("Goblin_No Supports.STL", "unsupported", None, None, None, None, "stl"),
        ("Goblin_Left Arm.stl", None, None, None, "arm_left", None, "stl"),
        ("Goblin_Pre-Supported_75mm.stl", "presupported", 75, None, None, None, "stl"),
        ("Goblin_32mm.stl", None, 32, None, None, None, "stl"),
    ],
)
def test_detect_tokens(rules, name, support, scale, edition, part, version, fmt):
    ext = name.rsplit(".", 1)[1]
    t = detect_tokens(name, ext, rules)
    assert (t.support, t.scale_mm, t.edition, t.part, t.version, t.format) == (
        support, scale, edition, part, version, fmt)


def test_unsupported_is_not_matched_as_supported(rules):
    assert detect_tokens("Orc_unsupported", "stl", rules).support == "unsupported"
    assert detect_tokens("Orc_Unsupported_Supported", "stl", rules).support == "unsupported"


@pytest.mark.parametrize(
    "name, stem",
    [
        ("STL_Behir_Body_v02_Supported.stl", "behir"),
        ("Behir_Body_v02.stl", "behir"),
        ("LYS_Behir_32mm.lys", "behir"),
        ("Behir Hunter.stl", "behir hunter"),
        ("Supported.stl", "supported"),  # everything stripped: falls back to the raw stem
    ],
)
def test_model_stem(rules, name, stem):
    assert model_stem(name, rules) == stem


def test_fired_rule_ids_reported(rules):
    t = detect_tokens("STL_Behir_Body_v02_Supported_32mm_bust.stl", "stl", rules)
    assert t.support and t.scale_mm and t.edition and t.part
    assert len(t.fired) >= 4
    assert len(set(t.fired)) == len(t.fired)
    assert detect_tokens("Ogre.stl", "stl", rules).fired == ()


def test_fixture_paths_run_through_pipeline(rules):
    lines = Path(__file__).with_name("fixtures").joinpath("intake_paths.txt").read_text().splitlines()
    assert lines
    for line in lines:
        *dirs, fname = line.split("/")
        for seg in dirs:
            n = normalize_segment(seg, rules)
            assert n.display and n.key
            classify_segment(n, rules)
        assert model_stem(fname, rules)
