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


@pytest.mark.parametrize(
    "name, stem",
    [
        ("Shield Maiden.stl", "shield maiden"),
        ("Head Hunter.stl", "head hunter"),
        ("Wings of Fire.stl", "wings of fire"),
        ("Base Camp.stl", "base camp"),
        ("Behir_Body_v02.stl", "behir"),
        ("Behir_Body_Shield.stl", "behir"),
        ("Sandworm_Bust.stl", "sandworm"),
        ("Tower_Base.stl", "tower"),
        ("Models of Doom.stl", "models of doom"),
        ("STL_Models of Doom.stl", "models of doom"),
        ("3MF_Orc.3mf", "orc"),
    ],
)
def test_model_stem_trailing_only(rules, name, stem):
    assert model_stem(name, rules) == stem


def test_tower_base_still_reports_part(rules):
    assert detect_tokens("Tower_Base.stl", "stl", rules).part == "base"


def test_model_stem_explicit_ext(rules):
    assert model_stem("Ogre.Chief", rules, ext="") == "ogre chief"
    assert model_stem("Ogre.Chief", rules, ext="stl") == "ogre chief"
    assert model_stem("Ogre.stl", rules, ext="stl") == "ogre"


def test_malformed_scale_regex_is_skipped():
    rs = ruleset_from_rules([
        {"kind": "variant_token", "name": "bad", "facet": "scale", "match": "regex", "value": r"(x)mm", "result": "scale_mm"},
        {"kind": "variant_token", "name": "ok", "facet": "scale", "match": "regex", "value": r"(\d+)mm", "result": "scale_mm"},
    ])
    t = detect_tokens("Orc xmm 32mm", "stl", rs)
    assert t.scale_mm == 32 and t.fired == (2,)


def test_version_only_has_no_fired_rules(rules):
    # version and format come from fixed syntax and the extension, not rules; callers label them.
    t = detect_tokens("Orc_v3.stl", "stl", rules)
    assert t.version == "v3" and t.format == "stl" and t.fired == ()


@pytest.mark.parametrize(
    "name, support, edition, part",
    [
        ("DragonBust.stl", None, "bust", None),
        ("KnightSupported.stl", "presupported", None, None),
        ("KnightUnSupported.stl", "unsupported", None, None),
        ("OgreLeftArm.stl", None, None, "arm_left"),
        ("Knight_Not_Supported.stl", "unsupported", None, None),
        ("Knight NotSupported.stl", "unsupported", None, None),
        ("Knight non-supported.stl", "unsupported", None, None),
        ("Knight_Supportless.stl", "unsupported", None, None),
        ("Ogre_Base_Pressupported_32mm.stl", "presupported", "base", "base"),  # a common misspelling
        ("STLs_Robust.stl", None, None, None),  # no split inside a word or an all-caps run
    ],
)
def test_detect_tokens_camel_case_and_negation(rules, name, support, edition, part):
    t = detect_tokens(name, "stl", rules)
    assert (t.support, t.edition, t.part) == (support, edition, part)


def test_camel_case_scale(rules):
    assert detect_tokens("Goblin 32mmSupported.stl", "stl", rules).scale_mm == 32


def test_model_stem_is_not_camel_split(rules):
    assert model_stem("DragonBust.stl", rules) == "dragonbust"  # grouping keys must not move


@pytest.mark.parametrize(
    "segment, creator",
    [
        ("Loot Studios - 2023-04", "Loot Studios"),
        ("OPR", "One Page Rules"),
        ("Titan Forge", "Titan Forge"),
        ("Looter", None),
        ("Operator", None),
    ],
)
def test_builtin_studio_aliases(rules, segment, creator):
    cls = classify_segment(normalize_segment(segment, rules), rules)
    names = {a.rule_id: a.creator for a in rules.aliases}
    assert (names.get(cls.fired[0]) if cls.kind == "creator" else None) == creator
