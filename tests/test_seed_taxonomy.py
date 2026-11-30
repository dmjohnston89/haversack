import logging

from haversack.seed.taxonomy import KeywordMatcher, load_taxonomy, normalize


def test_normalize():
    assert normalize("CultistSorcerer_32mm") == " cultist sorcerer "
    assert normalize("Skeletons (2)") == " skeleton "
    assert normalize("Thing.STL") == " thing "


def test_phrase_whole_words():
    m = KeywordMatcher([("U", ["rat"])])
    assert m.match("Pirate Ship") is None
    assert m.match("Giant Rats") == ("U", "rat")


def test_suffix_match_long_words():
    assert KeywordMatcher([("F", ["daemon"])]).match("Plaguedaemon") == ("F", "daemon")
    assert KeywordMatcher([("X", ["bat"])]).match("Wombat") is None


def test_longest_phrase_wins():
    m = KeywordMatcher([("A", ["dragon"]), ("B", ["dragon turtle"])])
    assert m.match("Dragon Turtle") == ("B", "dragon turtle")


def test_tie_gives_none():
    assert KeywordMatcher([("A", ["owl"]), ("B", ["bear"])]).match("Owl Bear") is None


def test_builtin_tree_loads():
    t = load_taxonomy()
    for node in t.nodes.values():
        assert node.parent is None or node.parent in t.nodes
    assert t.is_leaf("Miniatures/Creatures/Undead")
    assert not t.is_leaf("Miniatures")
    assert "Miniatures/Creatures/Undead" in t.children("Miniatures/Creatures")
    assert t.nodes["Miniatures/Creatures/Undead"].name == "Undead"
    assert t.classify("Zombie Horde")[0] == "Miniatures/Creatures/Undead"
    assert t.classify("Monsters")[0] == "Miniatures/Creatures"


def test_extra_keywords_file(tmp_path, caplog):
    f = tmp_path / "extra.toml"
    f.write_text(
        '"Terrain & scenery/Modular tiles & walls" = ["brickforge"]\n"No/Such/Path" = ["zzz"]\n',
        encoding="utf-8",
    )
    with caplog.at_level(logging.WARNING):
        t = load_taxonomy(f)
    assert t.classify("Brickforge Walls")[0] == "Terrain & scenery/Modular tiles & walls"
    assert any("No/Such/Path" in r.getMessage() for r in caplog.records)
    assert t.classify("Zzz") is None


def test_ies_plurals_singularize():
    assert normalize("Mummies") == " mummy "
    assert normalize("Monstrosities") == " monstrosity "
    t = load_taxonomy()
    assert t.classify("Mummies")[0] == "Miniatures/Creatures/Undead"
    assert t.classify("Harpies")[0] == "Miniatures/Creatures/Monstrosities"
    assert t.classify("Monstrosities")[0] == "Miniatures/Creatures/Monstrosities"
    # "-ie" singulars meet their "-ies" plurals
    assert t.classify("Zombies")[0] == t.classify("Zombie")[0] == "Miniatures/Creatures/Undead"
    assert t.classify("Plaguezombies")[0] == "Miniatures/Creatures/Undead"


def test_best_lists_every_tied_target():
    m = KeywordMatcher([("A", ["skeleton"]), ("B", ["skeleton"]), ("C", ["archer"]), ("D", ["skeleton archer"])])
    assert m.best("Skeleton Knight") == [("A", "skeleton"), ("B", "skeleton")]
    assert m.match("Skeleton Knight") is None
    assert m.best("Skeleton Archers") == [("D", "skeleton archer")]
    assert m.best("Nothing Here") == []


def test_single_letter_and_empty_keywords_ignored():
    m = KeywordMatcher([("A", ["x", "--", "7", "wing"])])
    assert m.match("X Wing") == ("A", "wing")
    assert m.match("X Ray") is None


def test_extra_keywords_file_rejects_bad_values(tmp_path, caplog):
    f = tmp_path / "extra.toml"
    f.write_text(
        '"Miniatures/Creatures/Undead" = "boneman"\n'
        '"Miniatures/Creatures/Fiends" = ["hellspawn", 3]\n'
        '"Miniatures/Characters/Heroes" = ["x", "--", "swordsaint"]\n',
        encoding="utf-8",
    )
    base = load_taxonomy()
    with caplog.at_level(logging.WARNING):
        t = load_taxonomy(f)
    assert t.nodes["Miniatures/Creatures/Undead"].keywords == base.nodes["Miniatures/Creatures/Undead"].keywords
    assert t.nodes["Miniatures/Creatures/Fiends"].keywords == base.nodes["Miniatures/Creatures/Fiends"].keywords
    heroes = t.nodes["Miniatures/Characters/Heroes"].keywords
    assert "swordsaint" in heroes and "x" not in heroes and "--" not in heroes
    assert t.classify("O Ring") is None and t.classify("B Thing") is None
    assert t.classify("Swordsaint")[0] == "Miniatures/Characters/Heroes"
    text = caplog.text
    assert "Miniatures/Creatures/Undead" in text and "Miniatures/Creatures/Fiends" in text
