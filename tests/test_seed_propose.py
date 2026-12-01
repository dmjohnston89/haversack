import pytest

from haversack.intake.rules import load_builtin_rules, ruleset_from_rules
from haversack.seed.propose import map_curated, node_key, propose_creators
from haversack.seed.taxonomy import Node, Taxonomy, load_taxonomy


@pytest.fixture(scope="module")
def rules():
    return ruleset_from_rules(load_builtin_rules())


def by_key(cands):
    return {c.key: c for c in cands}


CREATURES = "miniatures/creatures"
CURATED_TREE = [
    "Monsters/Behir/b.stl",
    "Monsters/Undead/Skeleton A/s.stl",
    "Monsters/Undead/Skeleton B/s.stl",
    "Monsters/Marshland/Toad/t.stl",
    "Monsters/Marshland/Lizardfolk/l.stl",
    "Monsters/Blue Slaad/x.stl",
    "Monsters/blue-slaad/y.stl",
    "Monsters/Quux/q.stl",
    "Dice Things/tower.stl",
    "Minis/Paladin Set/p.stl",
    "Minis/Odd Thing/o.stl",
]


@pytest.fixture(scope="module")
def taxonomy():
    return load_taxonomy()


def mapped(paths, taxonomy, rules):
    folders, creatures = map_curated(paths, taxonomy, rules)
    return {f.path: f for f in folders}, {c.key: c for c in creatures}


def test_node_key():
    assert node_key("Miniatures/Creatures/Undead") == "miniatures/creatures/undead"
    assert node_key("Miniatures/Creatures/Giants & Ogres") == "miniatures/creatures/giants & ogres"


def test_map_curated(taxonomy, rules):
    folders, creatures = mapped(CURATED_TREE, taxonomy, rules)
    assert set(creatures) == {
        f"{CREATURES}/monstrosities/behir", f"{CREATURES}/undead/skeleton",
        f"{CREATURES}/beasts & animals/toad", f"{CREATURES}/goblinoids & orcs/lizardfolk",
        f"{CREATURES}/aberrations/blue slaad", f"{CREATURES}/quux"}
    behir = creatures[f"{CREATURES}/monstrosities/behir"]
    assert (behir.name, behir.parent_key, behir.folders, behir.files) == (
        "Behir", f"{CREATURES}/monstrosities", ("Monsters/Behir",), 1)
    skeleton = creatures[f"{CREATURES}/undead/skeleton"]
    assert (skeleton.name, skeleton.parent_key) == ("Skeleton", f"{CREATURES}/undead")
    assert skeleton.folders == ("Monsters/Undead/Skeleton A", "Monsters/Undead/Skeleton B") and skeleton.files == 2
    assert creatures[f"{CREATURES}/beasts & animals/toad"].parent_key == f"{CREATURES}/beasts & animals"
    assert creatures[f"{CREATURES}/goblinoids & orcs/lizardfolk"].parent_key == f"{CREATURES}/goblinoids & orcs"
    slaad = creatures[f"{CREATURES}/aberrations/blue slaad"]
    assert (slaad.name, slaad.folders, slaad.files) == ("Blue Slaad", ("Monsters/Blue Slaad", "Monsters/blue-slaad"), 2)
    assert creatures[f"{CREATURES}/quux"].parent_key == CREATURES

    assert set(folders) == {
        "Monsters", "Monsters/Behir", "Monsters/Undead", "Monsters/Undead/Skeleton A",
        "Monsters/Undead/Skeleton B", "Monsters/Marshland/Toad", "Monsters/Marshland/Lizardfolk",
        "Monsters/Blue Slaad", "Monsters/blue-slaad", "Monsters/Quux", "Dice Things",
        "Minis/Paladin Set", "Minis/Odd Thing"}  # no row for Marshland (a habitat) or Minis (no match)
    targets = {p: f.target_key for p, f in folders.items()}
    assert targets["Monsters"] == CREATURES and folders["Monsters"].files == 8
    assert (folders["Monsters"].phrase, folders["Dice Things"].phrase) == ("monster", "dice")
    assert targets["Monsters/Behir"] == f"{CREATURES}/monstrosities/behir"
    assert targets["Monsters/Undead"] == f"{CREATURES}/undead"
    assert targets["Monsters/Undead/Skeleton A"] == targets["Monsters/Undead/Skeleton B"] == f"{CREATURES}/undead/skeleton"
    assert targets["Monsters/Marshland/Toad"] == f"{CREATURES}/beasts & animals/toad"
    assert targets["Monsters/Blue Slaad"] == targets["Monsters/blue-slaad"] == f"{CREATURES}/aberrations/blue slaad"
    assert targets["Monsters/Quux"] == f"{CREATURES}/quux"
    assert targets["Dice Things"] == "gaming accessories/dice"
    assert targets["Minis/Paladin Set"] == "miniatures/characters/heroes"
    assert targets["Minis/Odd Thing"] is None and folders["Minis/Odd Thing"].phrase is None


def test_support_subfolders_do_not_make_a_container(taxonomy, rules):
    _, creatures = mapped(["Monsters/Behir/Supported/a.stl", "Monsters/Behir/Unsupported/b.stl"], taxonomy, rules)
    assert set(creatures) == {f"{CREATURES}/monstrosities/behir"}
    assert creatures[f"{CREATURES}/monstrosities/behir"].files == 2


def test_creature_with_one_child_folder_is_a_creature(taxonomy, rules):
    folders, creatures = mapped(["Monsters/Behir/Behir/b.stl"], taxonomy, rules)
    assert set(creatures) == {f"{CREATURES}/monstrosities/behir"}
    assert set(folders) == {"Monsters", "Monsters/Behir"}


def test_noise_cleaned_name(taxonomy, rules):
    _, creatures = mapped(
        ["Monsters/CultistSorcerer_32mm_Supported/c.stl", "Monsters/DD-yochlol-files/y.stl"], taxonomy, rules)
    assert {c.name for c in creatures.values()} == {"Cultist Sorcerer", "Yochlol"}


def test_trailing_number_dropped(taxonomy, rules):
    _, creatures = mapped(["Monsters/chain-devil-01/a.stl"], taxonomy, rules)
    assert creatures[f"{CREATURES}/fiends/chain devil"].name == "Chain Devil"


def test_dd_files_merges_with_plain_name(taxonomy, rules):
    _, creatures = mapped(["Monsters/DD-yochlol-files/a.stl", "Monsters/Yochlol/b.stl"], taxonomy, rules)
    c = creatures[f"{CREATURES}/fiends/yochlol"]
    assert c.files == 2 and len(c.folders) == 2


def test_unmatched_set_with_loose_files_is_unsorted(taxonomy, rules):
    folders, creatures = mapped(["Minis/loose.stl", "Minis/Odd Thing/o.stl", "Minis/Paladin/p.stl"], taxonomy, rules)
    assert creatures == {}
    assert {p: f.target_key for p, f in folders.items()} == {
        "Minis": None, "Minis/Odd Thing": None, "Minis/Paladin": "miniatures/characters/heroes"}
    assert folders["Minis"].files == 3


def test_matched_set_maps_whole(taxonomy, rules):
    folders, _ = mapped(["Dice Things/Tower/a.stl", "Dice Things/Odd/b.stl"], taxonomy, rules)
    assert {p: f.target_key for p, f in folders.items()} == {"Dice Things": "gaming accessories/dice"}


def test_parent_node_visits_children_under_it(rules):
    tax = Taxonomy({
        "Terrain": Node("Terrain", "Terrain", None, ("terrain",)),
        "Terrain/Buildings": Node("Terrain/Buildings", "Buildings", "Terrain", ("tavern",)),
        "Terrain/Nature": Node("Terrain/Nature", "Nature", "Terrain", ("tree",)),
        "Props": Node("Props", "Props", None, ("barrel",)),
    })
    folders, _ = mapped(
        ["Terrain Pack/Tavern/a.stl", "Terrain Pack/Thing/b.stl", "Terrain Pack/Big Tree/c.stl",
         "Terrain Pack/Barrel/d.stl"], tax, rules)
    # children whose name lands outside the set's node stay with the set's row
    assert {p: f.target_key for p, f in folders.items()} == {
        "Terrain Pack": "terrain", "Terrain Pack/Tavern": "terrain/buildings", "Terrain Pack/Big Tree": "terrain/nature"}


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


def test_family_folder_with_loose_files_maps_to_the_family(taxonomy, rules):
    folders, creatures = mapped(
        ["Monsters/Monstrosities/loose.stl", "Monsters/Monstrosities/Owlbear/o.stl",
         "Monsters/Monstrosities/Harpies/h.stl"], taxonomy, rules)
    mon = f"{CREATURES}/monstrosities"
    assert folders["Monsters/Monstrosities"].target_key == mon
    assert set(creatures) == {f"{mon}/owlbear", f"{mon}/harpies"}
    assert folders["Monsters/Monstrosities/Owlbear"].target_key == f"{mon}/owlbear"


def test_creature_key_never_takes_a_node_key(rules):
    tax = Taxonomy({
        "Miniatures": Node("Miniatures", "Miniatures", None, ()),
        "Miniatures/Creatures": Node("Miniatures/Creatures", "Creatures", "Miniatures", ("monster",)),
        "Miniatures/Creatures/Weird": Node("Miniatures/Creatures/Weird", "Weird", "Miniatures/Creatures", ()),
    })
    folders, creatures = mapped(["Monsters/Weird/w.stl", "Monsters/Gloop/g.stl"], tax, rules)
    assert set(creatures) == {f"{CREATURES}/gloop"}
    assert folders["Monsters/Weird"].target_key == f"{CREATURES}/weird"


def test_letter_variant_folders_are_one_creature(taxonomy, rules):
    folders, creatures = mapped(
        ["Monsters/Grave Zombies/A/a.stl", "Monsters/Grave Zombies/B/b.stl", "Monsters/Grave Zombies/C/c.stl"],
        taxonomy, rules)
    assert set(creatures) == {f"{CREATURES}/undead/grave zombies"}
    assert creatures[f"{CREATURES}/undead/grave zombies"].files == 3
    assert set(folders) == {"Monsters", "Monsters/Grave Zombies"}


def test_format_folders_are_one_creature(taxonomy, rules):
    _, creatures = mapped(["Monsters/Water Weird/obj/a.obj", "Monsters/Water Weird/stl/a.stl"], taxonomy, rules)
    assert set(creatures) == {f"{CREATURES}/elementals & constructs/water weird"}


def test_level_variants_merge_by_base_name(taxonomy, rules):
    _, creatures = mapped([
        "Monsters/Elementals/Air_Elemental_LvL1_Stls/a.stl", "Monsters/Elementals/Air_Elemental_LvL2_Stl/a.stl",
        "Monsters/Elementals/LvL1_Earth_Elemental_Stls/e.stl", "Monsters/Elementals/Earth_Elemental_LvL2_Stls/e.stl",
    ], taxonomy, rules)
    fam = f"{CREATURES}/elementals & constructs"
    assert set(creatures) == {f"{fam}/air elemental", f"{fam}/earth elemental"}
    assert creatures[f"{fam}/air elemental"].name == "Air Elemental"
    assert len(creatures[f"{fam}/earth elemental"].folders) == 2


def test_pose_folders_sharing_a_first_word_are_one_creature(taxonomy, rules):
    folders, creatures = mapped([
        "Monsters/Ropers/734 - Tentacle Rock (Large)/a.stl",
        "Monsters/Ropers/735 - Tentacle Rock Angry (Large)/b.stl",
        "Monsters/Ropers/Pre-Supported - 734 - Tentacle Rock (Large)/c.stl",
    ], taxonomy, rules)
    assert [c.name for c in creatures.values()] == ["Ropers"]
    assert next(iter(creatures.values())).parent_key == f"{CREATURES}/monstrosities"
    assert set(folders) == {"Monsters", "Monsters/Ropers"}


def test_distinct_creatures_in_a_habitat_stay_apart(taxonomy, rules):
    _, creatures = mapped(["Monsters/Bog/Toad/t.stl", "Monsters/Bog/Lizardfolk/l.stl"], taxonomy, rules)
    assert len(creatures) == 2


def test_files_subfolder_rolls_up_to_its_model(taxonomy, rules):
    folders, creatures = mapped(
        ["Pack/Bugbears 2025 - 123/files/a.stl", "Pack/Bugbears 2025 - 123/files/b.stl",
         "Pack/Needle Blight - 456/files/n.stl"], taxonomy, rules)
    assert {c.name for c in creatures.values()} == {"Bugbears", "Needle Blight"}
    bugbears = creatures[f"{CREATURES}/goblinoids & orcs/bugbears"]
    assert bugbears.folders == ("Pack/Bugbears 2025 - 123",) and bugbears.files == 2
    assert {p: f.target_key for p, f in folders.items()} == {
        "Pack/Bugbears 2025 - 123": f"{CREATURES}/goblinoids & orcs/bugbears",
        "Pack/Needle Blight - 456": f"{CREATURES}/plants, fungi & oozes/needle blight"}


def test_files_folder_inside_a_creature_folder(taxonomy, rules):
    _, creatures = mapped(["Monsters/Behir/files/b.stl", "Monsters/Behir/images/b.stl"], taxonomy, rules)
    assert set(creatures) == {f"{CREATURES}/monstrosities/behir"}


def test_a_noise_named_folder_is_never_a_creature(taxonomy, rules):
    folders, creatures = mapped(["Monsters/Undead/files/z.stl", "Monsters/Undead/Zombie/z.stl"], taxonomy, rules)
    assert set(creatures) == {f"{CREATURES}/undead/zombie"}
    assert "Monsters/Undead/files" not in folders  # its meshes fall under the Undead row
    assert folders["Monsters/Undead"].target_key == f"{CREATURES}/undead"
