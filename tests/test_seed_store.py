"""Seed store: scan/upsert of proposals, owner edits, apply to Category/Creator/aliases, report."""

from dataclasses import replace

import pytest
from conftest import make_tree
from sqlalchemy import func, select
from typer.testing import CliRunner

from haversack.archives.unpack import unpack_pending
from haversack.cli import app as cli_app
from haversack.config import Config, CuratedConfig, RootConfig
from haversack.db.engine import init_db, session_factory
from haversack.db.models import Category, Creator, CreatorAlias, Model, ModelCategory, Rule, SeedProposal
from haversack.scan.hasher import hash_pending
from haversack.scan.scanner import scan_root, sync_roots
from haversack.seed import store

BEHIR = b"behir-mesh-bytes" * 40

CURATED = {
    "Curated/Monsters/Behir/Behir_Body.stl": BEHIR,
    "Curated/Monsters/Undead/Skeleton A/s.stl": 110,
    "Curated/Monsters/Undead/Skeleton B/s.stl": 115,
    "Curated/Monsters/Marshland/Toad/t.stl": 120,
    "Curated/Monsters/Marshland/Lizardfolk/l.stl": 125,
    "Curated/Monsters/Blue Slaad/x.stl": 140,
    "Curated/Monsters/blue-slaad/y.stl": 145,
    "Curated/Monsters/Quux/q.stl": 130,
    "Curated/Dice Things/tower.stl": 150,
    "Curated/Minis/Paladin Set/p.stl": 155,
    "Curated/Minis/Paladin Set/p.png": 60,  # not a mesh: no category input, no report count
    "Curated/Minis/Odd Thing/o.stl": 160,
    "Downloads/Elsewhere/stray.stl": 165,  # outside the curated prefix
}
NAS = {
    "Creator A - March 2021/Behir/Behir_Body.stl": BEHIR,
    "Creator A - April 2021/Thing/thing.stl": 170,
    "Creator B Patreon/Set/x.stl": 180,
    "Creator B Patreon Extras/Set/y.stl": 190,
    "Creator C - May 2021/z.stl": 200,
    "Creator C - June 2021/w.stl": 210,
}
MINI = "miniatures"
CR = "miniatures/creatures"
UNDEAD = f"{CR}/undead"
SKELETON = f"{UNDEAD}/skeleton"
BEHIR_K = f"{CR}/monstrosities/behir"
SLAAD = f"{CR}/aberrations/blue slaad"
QUUX = f"{CR}/quux"
HEROES = "miniatures/characters/heroes"
TREE_NODES = 36
CREATURES = 6  # Behir, Skeleton, Toad, Lizardfolk, Blue Slaad, Quux


class SeedEnv:
    """A consolidated root holding the curated tree under `Curated`, plus a library (NAS) root."""

    def __init__(self, tmp_path):
        self.cur = tmp_path / "cur"
        self.nas = tmp_path / "nas"
        self.cur.mkdir()
        self.nas.mkdir()
        self.cfg = Config(
            data_dir=tmp_path / "data",
            roots=[
                RootConfig(name="cur", path=self.cur, kind="consolidated", priority=50),
                RootConfig(name="nas", path=self.nas, kind="library", priority=40),
            ],
            leftover_patterns=["_cleanup/**"],
            min_dup_size=0,
            min_free_bytes=0,
            curated=CuratedConfig(root="cur", prefix="Curated"),
        )
        self.engine = init_db(self.cfg)
        self.session = session_factory(self.engine)()

    def add(self, cur=None, nas=None):
        make_tree(self.cur, cur or {})
        make_tree(self.nas, nas or {})
        return self

    def index(self):
        sync_roots(self.session, self.cfg)
        for name in ("cur", "nas"):
            scan_root(self.session, self.cfg, name)
        unpack_pending(self.session, self.cfg)
        hash_pending(self.session, self.cfg, mode="all")
        return self

    def scan(self):
        result = store.scan(self.session, self.cfg)
        self.session.commit()
        return result

    def row(self, kind, key):
        return self.session.scalars(select(SeedProposal).where(SeedProposal.kind == kind, SeedProposal.key == key)).one()

    def count(self, model):
        return self.session.scalar(select(func.count()).select_from(model))

    def close(self):
        self.session.close()
        self.engine.dispose()


@pytest.fixture
def env(tmp_path):
    e = SeedEnv(tmp_path).add(CURATED, NAS).index()
    yield e
    e.close()


def test_scan_proposes_tree_and_folders(env):
    result = env.scan()
    assert result == {"categories": {"new": TREE_NODES + CREATURES, "kept": 0}, "creators": {"new": 3, "kept": 0},
                      "folders": {"mapped": 12, "unsorted": 1}, "keywords_file": None}
    rows = env.session.scalars(select(SeedProposal).where(SeedProposal.kind == "category")).all()
    tree = [r for r in rows if r.data["source"] == "taxonomy"]
    assert len(tree) == TREE_NODES and all(r.status == "proposed" and not r.edited for r in rows)
    assert {r.key for r in rows if r.data["source"] == "curated"} == {
        BEHIR_K, SKELETON, SLAAD, QUUX, f"{CR}/beasts & animals/toad", f"{CR}/goblinoids & orcs/lizardfolk"}
    mini, creatures, undead = env.row("category", MINI), env.row("category", CR), env.row("category", UNDEAD)
    assert (mini.role, mini.parent_id, creatures.role, creatures.parent_id) == ("set", None, "group", mini.id)
    assert (undead.name, undead.role, undead.parent_id) == ("Undead", "group", creatures.id)
    assert "zombie" in undead.data["keywords"]
    skeleton = env.row("category", SKELETON)
    assert (skeleton.name, skeleton.role, skeleton.parent_id) == ("Skeleton", "creature", undead.id)
    assert skeleton.data["keywords"] == ["Skeleton"] and skeleton.data["files"] == 2

    folders = {r.key: r for r in env.session.scalars(select(SeedProposal).where(SeedProposal.kind == "folder"))}
    assert len(folders) == 13 and "Minis" not in folders and "Monsters/Marshland" not in folders
    a = folders["Monsters/Undead/Skeleton A"]
    assert (a.name, a.parent_id, a.status, a.edited) == ("Skeleton A", skeleton.id, "proposed", False)
    assert a.data == {"files": 1, "pick": SKELETON, "phrase": "skeleton"}
    assert folders["Monsters"].parent_id == creatures.id and folders["Monsters"].data["files"] == 8
    assert folders["Minis/Paladin Set"].data["files"] == 1  # only the mesh
    assert folders["Minis/Odd Thing"].parent_id is None and folders["Minis/Odd Thing"].data["pick"] is None
    a = env.row("creator", "creator a")
    assert (a.name, a.status, a.data["folders"], a.data["source"]) == ("Creator A", "proposed", 2, "pattern")
    assert a.data["files"] >= 2
    assert env.count(Category) == 0 and env.count(Creator) == 0  # nothing written before apply


def test_scan_retires_untouched_old_proposals(env):
    old = {"folders": ["Monsters"], "files": 8, "source": "curated"}
    monsters = SeedProposal(kind="category", key="monsters", name="Monsters", role="set", status="proposed",
                            data=old, edited=False)
    minis = SeedProposal(kind="category", key="minis", name="Minis", role="set", status="confirmed",
                         data={**old, "folders": ["Minis"]}, edited=True)
    env.session.add_all([monsters, minis])
    env.session.flush()
    ogre = SeedProposal(kind="category", key="monsters/ogre", name="Ogre", role="creature", status="proposed",
                        parent_id=monsters.id, data={**old, "folders": ["Monsters/Ogre"]}, edited=False)
    lord = SeedProposal(kind="category", key="monsters/lord", name="Lord", role="creature", status="confirmed",
                        parent_id=monsters.id, data={**old, "folders": ["Monsters/Lord"]}, edited=True)
    env.session.add_all([ogre, lord])
    env.session.commit()
    env.scan()
    keys = set(env.session.scalars(select(SeedProposal.key).where(SeedProposal.kind == "category")))
    assert "monsters" not in keys and "monsters/ogre" not in keys  # untouched: gone
    assert {"minis", "monsters/lord"} <= keys  # reviewed: kept as they are
    env.session.expire_all()
    assert (minis.status, minis.name) == ("confirmed", "Minis")
    assert lord.status == "confirmed" and lord.parent_id is None  # its retired parent's place


def test_scan_without_keywords_file_falls_back(env, tmp_path, caplog):
    env.cfg = replace(env.cfg, curated=replace(env.cfg.curated, keywords=tmp_path / "missing.toml"))
    result = env.scan()
    assert result["folders"] == {"mapped": 12, "unsorted": 1}
    assert "missing.toml" in caplog.text


def test_scan_uses_local_keywords(env, tmp_path):
    extra = tmp_path / "local.toml"
    extra.write_text('"Miniatures/Characters/Heroes" = ["odd thing"]\n', encoding="utf-8")
    env.cfg = replace(env.cfg, curated=replace(env.cfg.curated, keywords=extra))
    assert env.scan()["folders"] == {"mapped": 13, "unsorted": 0}
    assert env.row("folder", "Minis/Odd Thing").parent_id == env.row("category", HEROES).id
    assert "odd thing" in env.row("category", HEROES).data["keywords"]


def test_rescan_keeps_folder_remap(env):
    env.scan()
    odd = env.row("folder", "Minis/Odd Thing")
    heroes = env.row("category", HEROES)
    store.edit(env.session, odd.id, parent_id=heroes.id)
    env.session.commit()
    assert odd.edited and odd.parent_id == heroes.id
    assert env.scan()["folders"] == {"mapped": 13, "unsorted": 0}
    env.session.expire_all()
    assert odd.parent_id == heroes.id and odd.data["pick"] is None
    store.edit(env.session, odd.id, parent_id=None)  # back to Unsorted, and it stays there
    env.session.commit()
    env.scan()
    env.session.expire_all()
    assert odd.parent_id is None


def test_vanished_untouched_folder_and_creature_go(env):
    env.scan()
    (env.cur / "Curated/Monsters/Quux/q.stl").unlink()
    env.index()
    env.scan()
    assert env.session.scalars(select(SeedProposal).where(SeedProposal.key.in_([QUUX, "Monsters/Quux"]))).all() == []


def test_category_for_path_uses_folders(env):
    env.scan()
    undead = env.row("category", UNDEAD)
    store.edit(env.session, undead.id, status="confirmed")
    store.apply_confirmed(env.session)
    env.session.commit()
    assert env.row("category", SKELETON).status == "proposed"
    for path in ("Monsters/Undead/Skeleton A", "Monsters/Undead/Skeleton A/sub", "Monsters/Undead"):
        assert store.category_for_path(env.session, path) == undead.applied_id
    assert store.category_for_path(env.session, "Monsters/Behir") is None  # nothing confirmed above it
    assert store.category_for_path(env.session, "Dice Things") is None

    store.edit(env.session, env.row("category", MINI).id, status="confirmed")
    store.edit(env.session, undead.id, status="dropped")
    store.apply_confirmed(env.session)
    env.session.commit()
    mini_cat = env.row("category", MINI).applied_id
    assert store.category_for_path(env.session, "Monsters/Undead/Skeleton A") == mini_cat  # nearest confirmed
    assert store.category_for_path(env.session, "Monsters/Behir") == mini_cat
    assert store.category_for_path(env.session, "Minis/Odd Thing") is None  # Unsorted
    assert store.category_for_path(env.session, "Dice Things") is None


def test_scan_marks_existing_creators_confirmed(env):
    env.session.add_all([Creator(name="creator a"), Creator(name="Hand Made")])
    env.session.commit()
    result = env.scan()
    assert result["creators"] == {"new": 4, "kept": 0}
    a = env.row("creator", "creator a")
    assert (a.status, a.data["source"], a.name) == ("confirmed", "existing", "creator a")
    assert a.applied_id == env.session.scalars(select(Creator.id).where(Creator.name == "creator a")).one()
    hand = env.row("creator", "hand made")  # an existing creator never mined is listed as confirmed too
    assert (hand.status, hand.data["source"]) == ("confirmed", "existing")


def test_rescan_keeps_review_state(env, tmp_path):
    env.scan()
    quux = env.row("category", QUUX)
    behir = env.row("category", BEHIR_K)
    heroes = env.row("category", HEROES)
    slaad = env.row("category", SLAAD)
    store.edit(env.session, quux.id, status="confirmed")
    store.edit(env.session, behir.id, name="Behir Lord")
    store.edit(env.session, heroes.id, status="dropped")
    store.edit(env.session, slaad.id, merged_into_id=quux.id)
    b = env.row("creator", "creator b")
    store.edit(env.session, b.id, status="dropped")
    env.session.commit()

    make_tree(env.cur, {"Curated/Monsters/Owlbear/owlbear.stl": 220, "Curated/Monsters/Quux/q2.stl": 230})
    env.index()
    result = env.scan()
    assert result["categories"] == {"new": 1, "kept": TREE_NODES + CREATURES}

    env.session.expire_all()
    assert (quux.status, quux.name, quux.data["files"]) == ("confirmed", "Quux", 2)  # files refreshed
    assert (behir.status, behir.name) == ("confirmed", "Behir Lord")
    assert heroes.status == "dropped"
    assert (slaad.status, slaad.merged_into_id) == ("merged", quux.id)
    assert b.status == "dropped"
    owlbear = env.row("category", f"{CR}/monstrosities/owlbear")
    assert owlbear.status == "proposed" and owlbear.parent_id == env.row("category", f"{CR}/monstrosities").id


def test_rescan_refreshes_untouched_proposals(env):
    env.scan()
    skeleton = env.row("category", SKELETON)
    undead = env.row("category", UNDEAD)
    skeleton.name = undead.name = "stale"
    env.session.commit()
    env.scan()
    env.session.expire_all()
    assert skeleton.name == "Skeleton" and skeleton.status == "proposed"
    assert undead.name == "Undead"


def test_apply_writes_only_confirmed(env):
    env.scan()
    mini = env.row("category", MINI)
    undead = env.row("category", UNDEAD)
    skeleton = env.row("category", SKELETON)
    quux = env.row("category", QUUX)
    behir = env.row("category", BEHIR_K)
    store.edit(env.session, mini.id, status="confirmed")
    store.edit(env.session, skeleton.id, status="confirmed")  # Undead and Creatures stay proposed: parent is Miniatures
    store.edit(env.session, quux.id, status="dropped")
    store.edit(env.session, behir.id, status="confirmed")
    store.edit(env.session, env.row("creator", "creator b").id, status="dropped")
    result = store.apply_confirmed(env.session)
    env.session.commit()
    assert result == {"categories": {"created": 3, "updated": 0, "keyword_rules": 2}, "creators": {"created": 0, "linked": 0, "aliases": 0}, "withdrawn": {"categories": 0, "aliases": 0, "rules": 0}}
    cats = {c.name: c for c in env.session.scalars(select(Category))}
    assert set(cats) == {"Miniatures", "Skeleton", "Behir"}
    assert all(c.source == "seed" for c in cats.values())
    assert cats["Miniatures"].parent_id is None
    assert cats["Skeleton"].parent_id == cats["Miniatures"].id and cats["Behir"].parent_id == cats["Miniatures"].id
    assert skeleton.applied_id == cats["Skeleton"].id and undead.applied_id is None and quux.applied_id is None
    assert env.count(Creator) == 0 and env.count(CreatorAlias) == 0

    tree = store.category_tree(env.session)
    assert [(t["path"], t["files"], t["folders"]) for t in tree] == [
        ("Miniatures", 0, []),
        ("Miniatures › Behir", 1, ["Monsters/Behir"]),
        ("Miniatures › Skeleton", 2, ["Monsters/Undead/Skeleton A", "Monsters/Undead/Skeleton B"])]
    assert tree[2]["id"] == cats["Skeleton"].id


def test_apply_twice_is_idempotent_and_renames(env):
    env.scan()
    for key in (MINI, CR, UNDEAD, SKELETON):
        store.edit(env.session, env.row("category", key).id, status="confirmed")
    store.edit(env.session, env.row("creator", "creator a").id, status="confirmed")
    store.apply_confirmed(env.session)
    env.session.commit()
    counts = tuple(env.count(m) for m in (Category, Creator, CreatorAlias, Rule))

    again = store.apply_confirmed(env.session)
    env.session.commit()
    assert again == {"categories": {"created": 0, "updated": 0, "keyword_rules": 0}, "creators": {"created": 0, "linked": 1, "aliases": 0}, "withdrawn": {"categories": 0, "aliases": 0, "rules": 0}}
    assert tuple(env.count(m) for m in (Category, Creator, CreatorAlias, Rule)) == counts

    skeleton = env.row("category", SKELETON)
    store.edit(env.session, skeleton.id, name="Skeleton Lord")
    renamed = store.apply_confirmed(env.session)
    env.session.commit()
    assert renamed["categories"] == {"created": 0, "updated": 1, "keyword_rules": 0}
    assert env.session.get(Category, skeleton.applied_id).name == "Skeleton Lord"
    assert tuple(env.count(m) for m in (Category, Creator, CreatorAlias, Rule)) == counts
    assert [t["path"] for t in store.category_tree(env.session)][-1] == "Miniatures › Creatures › Undead › Skeleton Lord"


def test_creator_apply_links_existing_and_adds_aliases(env):
    env.session.add(Creator(name="creator a"))
    env.session.commit()
    env.scan()
    a = env.row("creator", "creator a")
    c = env.row("creator", "creator c")
    store.edit(env.session, a.id, name="Creator A", add_spelling="CreatorA Minis")
    store.edit(env.session, c.id, merged_into_id=a.id)
    rules_before = env.count(Rule)
    result = store.apply_confirmed(env.session)
    env.session.commit()
    assert result["creators"] == {"created": 0, "linked": 1, "aliases": 3}
    (creator,) = env.session.scalars(select(Creator)).all()  # linked case-insensitively, never duplicated
    assert creator.name == "creator a" and a.applied_id == creator.id
    aliases = env.session.scalars(select(CreatorAlias).order_by(CreatorAlias.id)).all()
    assert [(x.pattern, x.pattern_type, x.source, x.creator_id) for x in aliases] == [
        ("creator a", "exact", "seed", creator.id),
        ("creatora minis", "exact", "seed", creator.id),
        ("creator c", "exact", "seed", creator.id),
    ]
    seed_rules = env.session.scalars(select(Rule).where(Rule.origin == "seed").order_by(Rule.id)).all()
    assert env.count(Rule) == rules_before + 3
    assert [r.payload for r in seed_rules] == [
        {"name": f"seed-alias-{k}", "pattern": k, "pattern_type": "exact", "creator": "creator a"}
        for k in ("creator a", "creatora minis", "creator c")]
    assert all(r.kind == "creator_alias" and r.enabled for r in seed_rules)
    assert c.applied_id is None and env.session.scalars(select(Creator.name)).all() == ["creator a"]


def test_creator_apply_creates_new_creator(env):
    env.scan()
    store.edit(env.session, env.row("creator", "creator b").id, status="confirmed")
    result = store.apply_confirmed(env.session)
    assert result["creators"] == {"created": 1, "linked": 0, "aliases": 1}
    assert env.session.scalars(select(Creator.name)).all() == ["Creator B"]


def test_merge_validation(env):
    env.scan()
    cat = env.row("category", QUUX)
    other = env.row("category", BEHIR_K)
    third = env.row("category", SLAAD)
    creator = env.row("creator", "creator a")
    folder = env.row("folder", "Minis/Odd Thing")
    with pytest.raises(ValueError):
        store.edit(env.session, cat.id, merged_into_id=creator.id)
    with pytest.raises(ValueError):
        store.edit(env.session, cat.id, merged_into_id=cat.id)
    store.edit(env.session, other.id, merged_into_id=third.id)
    with pytest.raises(ValueError):  # the target is itself merged
        store.edit(env.session, cat.id, merged_into_id=other.id)
    with pytest.raises(ValueError):
        store.edit(env.session, cat.id, role="villain")
    with pytest.raises(ValueError):
        store.edit(env.session, creator.id, role="set")
    with pytest.raises(ValueError):
        store.edit(env.session, cat.id, status="merged")  # merging needs a target
    with pytest.raises(ValueError):
        store.edit(env.session, env.row("category", MINI).id, parent_id=env.row("category", SKELETON).id)  # a cycle
    with pytest.raises(ValueError):
        store.edit(env.session, creator.id, parent_id=cat.id)  # creators have no parent
    with pytest.raises(ValueError):
        store.edit(env.session, folder.id, parent_id=creator.id)  # a folder maps to a category only
    with pytest.raises(ValueError):
        store.edit(env.session, folder.id, parent_id=env.row("folder", "Monsters").id)
    with pytest.raises(ValueError):
        store.edit(env.session, folder.id, merged_into_id=env.row("folder", "Monsters").id)
    with pytest.raises(ValueError):
        store.edit(env.session, folder.id, role="set")
    with pytest.raises(store.NotFound):
        store.edit(env.session, 999999, status="confirmed")


def test_add_category(env):
    env.scan()
    heroes = env.row("category", HEROES)
    one = store.add_category(env.session, "Knights", heroes.id)
    two = store.add_category(env.session, "Knights", heroes.id)
    assert (one.key, one.status, one.parent_id, one.edited) == (f"{HEROES}/knights", "confirmed", heroes.id, True)
    assert two.key != one.key
    with pytest.raises(ValueError):
        store.add_category(env.session, "  ", None)
    with pytest.raises(ValueError):
        store.add_category(env.session, "X", env.row("creator", "creator a").id)
    with pytest.raises(ValueError):
        store.add_category(env.session, "X", env.row("folder", "Monsters").id)


def _seed_aliases(env, key):
    return env.session.scalars(select(CreatorAlias).where(
        CreatorAlias.source == "seed", CreatorAlias.pattern == key)).all()


def _seed_rules(env, key, enabled=True):
    return [r for r in env.session.scalars(select(Rule).where(
        Rule.origin == "seed", Rule.kind == "creator_alias", Rule.enabled.is_(enabled)))
        if r.payload.get("pattern") == key]


def _link(env, category_id):
    model = Model(name=f"model for {category_id}")
    env.session.add(model)
    env.session.flush()
    env.session.add(ModelCategory(model_id=model.id, category_id=category_id))
    env.session.flush()
    return model


def _links(env, model):
    return env.session.scalars(select(ModelCategory.category_id).where(ModelCategory.model_id == model.id)).all()


def test_drop_after_apply_withdraws_creator_aliases(env):
    env.scan()
    b = env.row("creator", "creator b")
    store.edit(env.session, b.id, status="confirmed")
    store.apply_confirmed(env.session)
    env.session.commit()
    creator_id = b.applied_id
    assert _seed_aliases(env, "creator b") and _seed_rules(env, "creator b")
    rules = env.count(Rule)

    store.edit(env.session, b.id, status="dropped")
    result = store.apply_confirmed(env.session)
    env.session.commit()
    assert result["withdrawn"] == {"categories": 0, "aliases": 1, "rules": 1}
    assert _seed_aliases(env, "creator b") == [] and _seed_rules(env, "creator b") == []
    assert env.session.get(Creator, creator_id).name == "Creator B"  # the Creator row stays
    assert env.count(Rule) == rules  # disabled, not deleted

    store.edit(env.session, b.id, status="confirmed")  # confirming again brings them back, no duplicates
    store.apply_confirmed(env.session)
    env.session.commit()
    assert len(_seed_aliases(env, "creator b")) == 1 and len(_seed_rules(env, "creator b")) == 1
    assert env.count(Rule) == rules


def test_merge_after_apply_moves_category_links(env):
    env.scan()
    quux = env.row("category", QUUX)
    slaad = env.row("category", SLAAD)
    for row in (env.row("category", MINI), quux, slaad):
        store.edit(env.session, row.id, status="confirmed")
    store.apply_confirmed(env.session)
    env.session.commit()
    old_id = slaad.applied_id
    only_slaad = _link(env, old_id)
    both = _link(env, old_id)
    env.session.add(ModelCategory(model_id=both.id, category_id=quux.applied_id))
    env.session.commit()

    store.edit(env.session, slaad.id, merged_into_id=quux.id)
    result = store.apply_confirmed(env.session)
    env.session.commit()
    assert result["withdrawn"]["categories"] == 1
    assert env.session.get(Category, old_id) is None and slaad.applied_id is None
    assert _links(env, only_slaad) == [quux.applied_id]
    assert _links(env, both) == [quux.applied_id]  # the duplicate link is not doubled
    quux_node = next(t for t in store.category_tree(env.session) if t["proposal_id"] == quux.id)
    assert quux_node["folders"] == ["Monsters/Blue Slaad", "Monsters/Quux", "Monsters/blue-slaad"]  # merged in
    assert quux_node["files"] == 3
    assert store.category_for_path(env.session, "Monsters/Blue Slaad") == quux.applied_id


def test_dropped_category_in_use_is_kept(env):
    env.scan()
    creatures = env.row("category", CR)
    undead = env.row("category", UNDEAD)
    skeleton = env.row("category", SKELETON)
    quux = env.row("category", QUUX)
    for row in (creatures, undead, skeleton, quux):
        store.edit(env.session, row.id, status="confirmed")
    store.apply_confirmed(env.session)
    env.session.commit()
    skeleton_cat, undead_cat, quux_cat = skeleton.applied_id, undead.applied_id, quux.applied_id
    model = _link(env, skeleton_cat)
    env.session.commit()

    for row in (undead, skeleton, quux):
        store.edit(env.session, row.id, status="dropped")
    result = store.apply_confirmed(env.session)
    env.session.commit()
    assert result["withdrawn"]["categories"] == 2  # the unused Undead and Quux go
    assert env.session.get(Category, undead_cat) is None and env.session.get(Category, quux_cat) is None
    kept = env.session.get(Category, skeleton_cat)
    assert kept is not None and skeleton.applied_id == skeleton_cat and _links(env, model) == [skeleton_cat]
    assert kept.parent_id == creatures.applied_id  # re-parented past the deleted Undead
    assert [t["path"] for t in store.category_tree(env.session)] == ["Creatures"]


def test_vanished_spelling_alias_withdrawn(env):
    env.scan()
    a = env.row("creator", "creator a")
    a.data = {**a.data, "spellings": [*a.data["spellings"], "CA Old"]}  # as an earlier scan had mined it
    store.edit(env.session, a.id, status="confirmed")
    assert store.apply_confirmed(env.session)["creators"]["aliases"] == 2
    env.session.commit()
    assert _seed_aliases(env, "ca old")

    env.scan()  # the folders no longer give "CA Old"
    result = store.apply_confirmed(env.session)
    env.session.commit()
    assert result["withdrawn"] == {"categories": 0, "aliases": 1, "rules": 1}
    assert _seed_aliases(env, "ca old") == [] and _seed_rules(env, "ca old") == []
    assert _seed_aliases(env, "creator a") and _seed_rules(env, "creator a")


def test_report_counts_nas_copies(env):
    env.scan()
    a = env.row("creator", "creator a")
    store.edit(env.session, a.id, status="confirmed")
    store.edit(env.session, env.row("category", MINI).id, status="confirmed")
    store.apply_confirmed(env.session)
    env.session.commit()
    rep = store.report(env.session, env.cfg)
    files = rep["curated_files"]
    assert (files["total"], files["with_nas_copy"], files["nas_copy_under_creator"]) == (11, 1, 1)
    assert files["by_set"] == {
        "Dice Things": {"total": 1, "with_nas_copy": 0}, "Minis": {"total": 2, "with_nas_copy": 0},
        "Monsters": {"total": 8, "with_nas_copy": 1}}
    total = TREE_NODES + CREATURES
    assert rep["categories"]["confirmed"] == 1 and rep["categories"]["proposed"] == total - 1
    by_set = rep["categories"]["by_set"]
    assert by_set["Miniatures"] == {"confirmed": 1, "proposed": 19 + CREATURES - 1}  # 19 tree nodes, itself included
    assert by_set["Gaming accessories"] == {"confirmed": 0, "proposed": 6}
    assert sum(v["confirmed"] + v["proposed"] for v in by_set.values()) == total
    assert rep["folders"] == {"mapped": 12, "unsorted": 1}
    assert rep["creators"]["confirmed"] == 1 and rep["creators"]["aliases"] == 1


def test_cli_seed_scan_and_report(env, tmp_path):
    cfg = tmp_path / "haversack.toml"
    cfg.write_text(
        f'data_dir = "{env.cfg.data_dir.as_posix()}"\n'
        f'[[roots]]\nname = "cur"\npath = "{env.cur.as_posix()}"\nkind = "consolidated"\n'
        f'[[roots]]\nname = "nas"\npath = "{env.nas.as_posix()}"\nkind = "library"\n'
        f'[curated]\nroot = "cur"\nprefix = "Curated"\n'
    )
    env.close()
    runner = CliRunner()
    result = runner.invoke(cli_app, ["seed", "scan", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    assert "Backup:" in result.output
    assert "categories" in result.output and "creators" in result.output
    assert "Folders: 12 mapped, 1 unsorted" in result.output
    assert list((env.cfg.data_dir / "backups").glob("haversack-*.db"))
    result = runner.invoke(cli_app, ["seed", "report", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    for text in ("with_nas_copy", "Monsters", "Minis", "aliases", "Miniatures", "Folders: 12 mapped, 1 unsorted"):
        assert text in result.output


def _keyword_rules(env, enabled=True):
    return [r for r in env.session.scalars(select(Rule).where(
        Rule.origin == "seed", Rule.kind == "category_keyword", Rule.enabled.is_(enabled)))]


def test_keyword_edits(env):
    env.scan()
    undead = env.row("category", UNDEAD)
    assert "mummy" in store.keywords(undead) and undead.status == "proposed"
    store.edit(env.session, undead.id, add_keyword="bonewalker")
    store.edit(env.session, undead.id, remove_keyword="mummy")
    assert undead.status == "confirmed"
    words = store.keywords(undead)
    assert "bonewalker" in words and "mummy" not in words
    with pytest.raises(ValueError):
        store.edit(env.session, env.row("creator", "creator b").id, add_keyword="x")
    env.session.commit()
    env.scan()
    words = store.keywords(env.row("category", UNDEAD))
    assert "bonewalker" in words and "mummy" not in words
    # an untouched row keeps nothing extra, and a reviewed one is not refreshed over the edits
    assert store.keywords(env.row("category", HEROES)) == list(env.row("category", HEROES).data["keywords"])


def test_apply_writes_keyword_rules(env):
    env.scan()
    undead = env.row("category", UNDEAD)
    store.edit(env.session, env.row("category", MINI).id, status="confirmed")
    store.edit(env.session, env.row("category", CR).id, status="confirmed")
    store.edit(env.session, undead.id, status="confirmed")
    result = store.apply_confirmed(env.session)
    env.session.commit()
    assert result["categories"]["keyword_rules"] >= 1
    rules = [r for r in _keyword_rules(env) if r.payload["name"] == f"seed-category-{UNDEAD}"]
    assert len(rules) == 1
    assert rules[0].payload["category_id"] == undead.applied_id
    assert rules[0].payload["keywords"] == store.keywords(undead)
    store.apply_confirmed(env.session)
    env.session.commit()
    assert result and len([r for r in env.session.scalars(select(Rule).where(
        Rule.kind == "category_keyword", Rule.origin == "seed"))]) == len(_keyword_rules(env))
    assert store.apply_confirmed(env.session)["categories"]["keyword_rules"] == 0
    store.edit(env.session, undead.id, status="dropped")
    store.apply_confirmed(env.session)
    env.session.commit()
    assert not [r for r in _keyword_rules(env) if r.payload["name"] == f"seed-category-{UNDEAD}"]
    assert [r for r in _keyword_rules(env, enabled=False) if r.payload["name"] == f"seed-category-{UNDEAD}"]


def test_scan_reports_keywords_file(env, tmp_path):
    assert env.scan()["keywords_file"] is None
    extra = tmp_path / "local.toml"
    extra.write_text('"Miniatures/Characters/Heroes" = ["odd thing"]\n', encoding="utf-8")
    env.cfg = replace(env.cfg, curated=replace(env.cfg.curated, keywords=extra))
    assert env.scan()["keywords_file"] == "ok"
    env.cfg = replace(env.cfg, curated=replace(env.cfg.curated, keywords=tmp_path / "missing.toml"))
    assert env.scan()["keywords_file"].startswith("skipped: ")
    bad = tmp_path / "bad.toml"
    bad.write_text("this is = = not toml\n", encoding="utf-8")
    env.cfg = replace(env.cfg, curated=replace(env.cfg.curated, keywords=bad))
    flag = env.scan()["keywords_file"]
    assert flag.startswith("skipped: ") and "TOMLDecodeError" in flag


def test_cli_seed_scan_prints_skipped_keywords_file(env, tmp_path):
    cfg = tmp_path / "haversack.toml"
    cfg.write_text(
        f'data_dir = "{env.cfg.data_dir.as_posix()}"\n'
        f'[[roots]]\nname = "cur"\npath = "{env.cur.as_posix()}"\nkind = "consolidated"\n'
        f'[[roots]]\nname = "nas"\npath = "{env.nas.as_posix()}"\nkind = "library"\n'
        f'[curated]\nroot = "cur"\nprefix = "Curated"\nkeywords = "{(tmp_path / "missing.toml").as_posix()}"\n'
    )
    env.close()
    result = CliRunner().invoke(cli_app, ["seed", "scan", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    assert "Keywords file skipped: " in result.output and "missing.toml" in result.output


def test_report_tree_counts_keywords(env, tmp_path):
    env.scan()
    undead = env.row("category", UNDEAD)
    store.edit(env.session, undead.id, status="confirmed")
    store.edit(env.session, undead.id, add_keyword="bonewalker")
    env.session.commit()
    tree = {t["proposal_id"]: t for t in store.report(env.session, env.cfg)["categories"]["tree"]}
    assert tree[undead.id]["keywords"] == len(store.keywords(undead)) > 1
    cfg = tmp_path / "haversack.toml"
    cfg.write_text(
        f'data_dir = "{env.cfg.data_dir.as_posix()}"\n'
        f'[[roots]]\nname = "cur"\npath = "{env.cur.as_posix()}"\nkind = "consolidated"\n'
        f'[curated]\nroot = "cur"\nprefix = "Curated"\n'
    )
    env.close()
    result = CliRunner().invoke(cli_app, ["seed", "report", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    line = next(ln for ln in result.output.splitlines() if "Undead" in ln)
    assert str(len(store.keywords(undead))) in line.split()
    assert "keywords" in result.output


def test_folders_follow_merges_and_flag_dropped_categories(env):
    env.scan()
    skeleton, undead = env.row("category", SKELETON), env.row("category", UNDEAD)
    slaad = env.row("category", SLAAD)
    store.edit(env.session, skeleton.id, merged_into_id=undead.id)
    store.edit(env.session, undead.id, status="confirmed")
    store.edit(env.session, slaad.id, status="dropped")
    env.session.commit()
    mapping = store.folder_mapping(env.session)
    a, und = env.row("folder", "Monsters/Undead/Skeleton A"), env.row("folder", "Monsters/Undead")
    assert mapping[a.id] == (undead.id, None) and mapping[und.id] == (undead.id, None)
    blue = env.row("folder", "Monsters/Blue Slaad")
    assert mapping[blue.id] == (None, "Blue Slaad")
    odd = env.row("folder", "Minis/Odd Thing")
    assert mapping[odd.id] == (None, None)
    node = next(t for t in store.category_tree(env.session) if t["proposal_id"] == undead.id)
    assert {"Monsters/Undead", "Monsters/Undead/Skeleton A", "Monsters/Undead/Skeleton B"} <= set(node["folders"])
    assert node["files"] == 4  # each folder row's own count, summed


def test_folder_cannot_map_to_dropped_or_merged_category(env):
    env.scan()
    odd = env.row("folder", "Minis/Odd Thing")
    skeleton, undead, slaad = env.row("category", SKELETON), env.row("category", UNDEAD), env.row("category", SLAAD)
    store.edit(env.session, skeleton.id, merged_into_id=undead.id)
    store.edit(env.session, slaad.id, status="dropped")
    for target in (skeleton, slaad, env.row("creator", "creator a")):
        with pytest.raises(ValueError):
            store.edit(env.session, odd.id, parent_id=target.id)
    store.edit(env.session, odd.id, parent_id=undead.id)
    assert odd.parent_id == undead.id
