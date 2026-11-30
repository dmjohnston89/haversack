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
