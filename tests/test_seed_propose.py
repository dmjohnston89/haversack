import pytest

from haversack.intake.rules import load_builtin_rules, ruleset_from_rules
from haversack.seed.propose import propose_categories, propose_creators


@pytest.fixture(scope="module")
def rules():
    return ruleset_from_rules(load_builtin_rules())


def by_key(cands):
    return {c.key: c for c in cands}


def test_sets_and_creatures(rules):
    cands = propose_categories([
        "Monsters/Behir/Behir/Supported/Behir_Body.stl",
        "Monsters/blue-slaad/blue_slaad.stl",
        "Minis/Knight/knight.stl",
    ], rules)
    assert [(c.key, c.role) for c in cands] == [
        ("minis", "set"), ("monsters", "set"),
        ("monsters/behir", "creature"), ("monsters/blue slaad", "creature")]
    k = by_key(cands)
    assert k["monsters/behir"].name == "Behir"
    assert k["monsters/blue slaad"].name == "Blue Slaad"
    assert k["monsters/behir"].parent_key == "monsters" and k["monsters"].parent_key is None


def test_group_folder(rules):
    k = by_key(propose_categories(
        ["Monsters/Aberrations/Nothic/n.stl", "Monsters/Aberrations/Gauth/g.stl"], rules))
    assert k["monsters/aberrations"].role == "group"
    assert k["monsters/aberrations"].parent_key == "monsters"
    for name in ("nothic", "gauth"):
        c = k[f"monsters/aberrations/{name}"]
        assert c.role == "creature" and c.parent_key == "monsters/aberrations"


def test_creature_with_one_child_folder_is_not_a_group(rules):
    k = by_key(propose_categories(["Monsters/Behir/Behir/b.stl"], rules))
    assert k["monsters/behir"].role == "creature"
    assert set(k) == {"monsters", "monsters/behir"}


def test_support_subfolders_do_not_make_a_group(rules):
    k = by_key(propose_categories(
        ["Monsters/Behir/Supported/a.stl", "Monsters/Behir/Unsupported/b.stl"], rules))
    assert k["monsters/behir"].role == "creature"


def test_duplicate_spellings_merge(rules):
    k = by_key(propose_categories(["Monsters/blue-slaad/a.stl", "Monsters/Blue Slaad/b.stl"], rules))
    c = k["monsters/blue slaad"]
    assert c.folders == ("Monsters/Blue Slaad", "Monsters/blue-slaad")
    assert c.files == 2


def test_noise_cleaned_name(rules):
    k = by_key(propose_categories(
        ["Monsters/CultistSorcerer_32mm_Supported/c.stl", "Monsters/DD-yochlol-files/y.stl"], rules))
    assert {c.name for c in k.values() if c.role == "creature"} == {"Cultist Sorcerer", "Yochlol"}


def test_trailing_number_dropped(rules):
    k = by_key(propose_categories(["Monsters/chain-devil-01/a.stl"], rules))
    assert k["monsters/chain devil"].name == "Chain Devil"


def test_dd_files_merges_with_plain_name(rules):
    k = by_key(propose_categories(["Monsters/DD-yochlol-files/a.stl", "Monsters/Yochlol/b.stl"], rules))
    c = k["monsters/yochlol"]
    assert c.files == 2 and len(c.folders) == 2


def test_other_sets_have_no_children(rules):
    cands = propose_categories(["Minis/Knight/knight.stl"], rules)
    assert [(c.key, c.role) for c in cands] == [("minis", "set")]


def test_creator_from_patterns(rules):
    cands = propose_creators([
        "Creator A - March 2021/x/y.stl",
        "Creator A - April 2021/z.stl",
        "Patreon - creator a/w.stl",
        "Creator B - May 2021/q.stl",
    ], rules)
    assert [c.key for c in cands] == ["creator a"]
    c = cands[0]
    assert c.folders == 3 and c.source == "pattern"
    assert c.name == "Creator A" and set(c.spellings) == {"Creator A", "creator a"}
    assert len(c.examples) == 3


def test_creator_min_folders_one_keeps_singletons(rules):
    cands = propose_creators(["Creator B - May 2021/q.stl"], rules, min_folders=1)
    assert [c.key for c in cands] == ["creator b"]


def test_creator_single_big_folder_kept_by_file_count(rules):
    cands = propose_creators([
        "Patreon - Creator X/Set 1/a.stl",
        "Patreon - Creator X/Set 1/b.stl",
        "Patreon - Creator X/Set 2/deep/c.stl",
    ], rules)
    assert [(c.key, c.folders, c.files, c.source) for c in cands] == [("creator x", 1, 3, "pattern")]


def test_creator_single_small_folder_dropped(rules):
    assert propose_creators(["Patreon - Creator X/Set 1/a.stl", "Patreon - Creator X/b.stl"], rules) == []


def test_creator_files_counts_thumbnails_and_release_children(rules):
    thumbs = propose_creators([
        "Pack 1/Product Thumbnails_Line C_May 2026_X.jpg",
        "Pack 2/Product Thumbnails_Line C_May 2026_X.jpg",
    ], rules)
    assert [(c.folders, c.files) for c in thumbs] == [(2, 2)]
    rel = propose_creators(["Studio D/2021-03 Set/a.stl", "Studio D/2021-03 Set/b.stl", "Studio D/2021-04 Set/c.stl"], rules)
    assert [(c.folders, c.files) for c in rel] == [(2, 3)]


def test_creator_from_thumbnails(rules):
    cands = propose_creators([
        "Pack 1/Product Thumbnails_Line C_May 2026_X.jpg",
        "Pack 2/Product Thumbnails_Line C_May 2026_X.jpg",
    ], rules)
    assert [(c.name, c.source, c.folders) for c in cands] == [("Line C", "thumbnail", 2)]


def test_creator_from_release_parent(rules):
    cands = propose_creators(["Studio D/2021-03 Set/a.stl", "Studio D/2021-04 Set/b.stl"], rules)
    assert [(c.name, c.source, c.folders) for c in cands] == [("Studio D", "release-parent", 2)]
