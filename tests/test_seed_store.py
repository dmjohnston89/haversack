"""Seed store: scan/upsert of proposals, owner edits, apply to Category/Creator/aliases, report."""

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
    "Curated/Monsters/Aberrations/Nothic/nothic.stl": 110,
    "Curated/Monsters/Aberrations/Gauth/gauth.stl": 120,
    "Curated/Monsters/Ogre/ogre.stl": 130,
    "Curated/Monsters/Blue Slaad/slaad.stl": 140,
    "Curated/Minis/Knight/knight.stl": 150,
    "Curated/Minis/Knight/knight.png": 60,  # not a mesh: no category input, no report count
    "Downloads/Elsewhere/stray.stl": 160,  # outside the curated prefix
}
NAS = {
    "Creator A - March 2021/Behir/Behir_Body.stl": BEHIR,
    "Creator A - April 2021/Thing/thing.stl": 170,
    "Creator B Patreon/Set/x.stl": 180,
    "Creator B Patreon Extras/Set/y.stl": 190,
    "Creator C - May 2021/z.stl": 200,
    "Creator C - June 2021/w.stl": 210,
}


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


def test_scan_creates_proposals(env):
    result = env.scan()
    assert result == {"categories": {"new": 8, "kept": 0}, "creators": {"new": 3, "kept": 0}}
    rows = env.session.scalars(select(SeedProposal).where(SeedProposal.kind == "category")).all()
    assert {r.key for r in rows} == {
        "minis", "monsters", "monsters/behir", "monsters/aberrations", "monsters/aberrations/nothic",
        "monsters/aberrations/gauth", "monsters/ogre", "monsters/blue slaad"}
    assert all(r.status == "proposed" and not r.edited for r in rows)
    nothic = env.row("category", "monsters/aberrations/nothic")
    group = env.row("category", "monsters/aberrations")
    assert nothic.parent_id == group.id and group.parent_id == env.row("category", "monsters").id
    assert (nothic.name, nothic.role, group.role) == ("Nothic", "creature", "group")
    assert nothic.data["folders"] == ["Monsters/Aberrations/Nothic"] and nothic.data["files"] == 1
    assert env.row("category", "minis").data["files"] == 1  # only the mesh
    a = env.row("creator", "creator a")
    assert (a.name, a.status, a.data["folders"], a.data["source"]) == ("Creator A", "proposed", 2, "pattern")
    assert a.data["files"] >= 2
    assert env.count(Category) == 0 and env.count(Creator) == 0  # nothing written before apply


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
    ogre = env.row("category", "monsters/ogre")
    behir = env.row("category", "monsters/behir")
    knight_set = env.row("category", "minis")
    slaad = env.row("category", "monsters/blue slaad")
    store.edit(env.session, ogre.id, status="confirmed")
    store.edit(env.session, behir.id, name="Behir Lord")
    store.edit(env.session, knight_set.id, status="dropped")
    store.edit(env.session, slaad.id, merged_into_id=ogre.id)
    b = env.row("creator", "creator b")
    store.edit(env.session, b.id, status="dropped")
    env.session.commit()

    make_tree(env.cur, {"Curated/Monsters/Owlbear/owlbear.stl": 220, "Curated/Monsters/Ogre/ogre2.stl": 230})
    env.index()
    result = env.scan()
    assert result["categories"] == {"new": 1, "kept": 8}

    env.session.expire_all()
    assert (ogre.status, ogre.name, ogre.data["files"]) == ("confirmed", "Ogre", 2)  # files refreshed
    assert (behir.status, behir.name) == ("confirmed", "Behir Lord")
    assert knight_set.status == "dropped"
    assert (slaad.status, slaad.merged_into_id) == ("merged", ogre.id)
    assert b.status == "dropped"
    owlbear = env.row("category", "monsters/owlbear")
    assert owlbear.status == "proposed" and owlbear.parent_id == env.row("category", "monsters").id


def test_rescan_refreshes_untouched_proposals(env):
    env.scan()
    nothic = env.row("category", "monsters/aberrations/nothic")
    nothic.name = "stale"
    env.session.commit()
    env.scan()
    env.session.expire_all()
    assert nothic.name == "Nothic" and nothic.status == "proposed"


def test_apply_writes_only_confirmed(env):
    env.scan()
    monsters = env.row("category", "monsters")
    group = env.row("category", "monsters/aberrations")
    nothic = env.row("category", "monsters/aberrations/nothic")
    gauth = env.row("category", "monsters/aberrations/gauth")
    behir = env.row("category", "monsters/behir")
    store.edit(env.session, monsters.id, status="confirmed")
    store.edit(env.session, nothic.id, status="confirmed")  # its group stays proposed: parent is Monsters
    store.edit(env.session, gauth.id, status="dropped")
    store.edit(env.session, behir.id, status="confirmed")
    store.edit(env.session, env.row("creator", "creator b").id, status="dropped")
    result = store.apply_confirmed(env.session)
    env.session.commit()
    assert result == {"categories": {"created": 3, "updated": 0}, "creators": {"created": 0, "linked": 0, "aliases": 0}, "withdrawn": {"categories": 0, "aliases": 0, "rules": 0}}
    cats = {c.name: c for c in env.session.scalars(select(Category))}
    assert set(cats) == {"Monsters", "Nothic", "Behir"}
    assert all(c.source == "seed" for c in cats.values())
    assert cats["Monsters"].parent_id is None
    assert cats["Nothic"].parent_id == cats["Monsters"].id and cats["Behir"].parent_id == cats["Monsters"].id
    assert nothic.applied_id == cats["Nothic"].id and group.applied_id is None and gauth.applied_id is None
    assert env.count(Creator) == 0 and env.count(CreatorAlias) == 0

    tree = store.category_tree(env.session)
    assert [(t["path"], t["files"]) for t in tree] == [
        ("Monsters", 5), ("Monsters › Behir", 1), ("Monsters › Nothic", 1)]
    assert tree[2]["id"] == cats["Nothic"].id


def test_apply_twice_is_idempotent_and_renames(env):
    env.scan()
    for key in ("monsters", "monsters/aberrations", "monsters/aberrations/nothic"):
        store.edit(env.session, env.row("category", key).id, status="confirmed")
    store.edit(env.session, env.row("creator", "creator a").id, status="confirmed")
    store.apply_confirmed(env.session)
    env.session.commit()
    counts = tuple(env.count(m) for m in (Category, Creator, CreatorAlias, Rule))

    again = store.apply_confirmed(env.session)
    env.session.commit()
    assert again == {"categories": {"created": 0, "updated": 0}, "creators": {"created": 0, "linked": 1, "aliases": 0}, "withdrawn": {"categories": 0, "aliases": 0, "rules": 0}}
    assert tuple(env.count(m) for m in (Category, Creator, CreatorAlias, Rule)) == counts

    nothic = env.row("category", "monsters/aberrations/nothic")
    store.edit(env.session, nothic.id, name="Nothic Seer")
    renamed = store.apply_confirmed(env.session)
    env.session.commit()
    assert renamed["categories"] == {"created": 0, "updated": 1}
    assert env.session.get(Category, nothic.applied_id).name == "Nothic Seer"
    assert tuple(env.count(m) for m in (Category, Creator, CreatorAlias, Rule)) == counts
    assert [t["path"] for t in store.category_tree(env.session)][-1] == "Monsters › Aberrations › Nothic Seer"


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
    cat = env.row("category", "monsters/ogre")
    other = env.row("category", "monsters/behir")
    third = env.row("category", "monsters/blue slaad")
    creator = env.row("creator", "creator a")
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
        store.edit(env.session, env.row("category", "monsters").id, parent_id=cat.id)  # a cycle
    with pytest.raises(store.NotFound):
        store.edit(env.session, 999999, status="confirmed")


def test_add_category(env):
    env.scan()
    minis = env.row("category", "minis")
    one = store.add_category(env.session, "Knights", minis.id)
    two = store.add_category(env.session, "Knights", minis.id)
    assert (one.key, one.status, one.parent_id, one.edited) == ("minis/knights", "confirmed", minis.id, True)
    assert two.key != one.key
    with pytest.raises(ValueError):
        store.add_category(env.session, "  ", None)
    with pytest.raises(ValueError):
        store.add_category(env.session, "X", env.row("creator", "creator a").id)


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
    ogre = env.row("category", "monsters/ogre")
    slaad = env.row("category", "monsters/blue slaad")
    for row in (env.row("category", "monsters"), ogre, slaad):
        store.edit(env.session, row.id, status="confirmed")
    store.apply_confirmed(env.session)
    env.session.commit()
    old_id = slaad.applied_id
    only_slaad = _link(env, old_id)
    both = _link(env, old_id)
    env.session.add(ModelCategory(model_id=both.id, category_id=ogre.applied_id))
    env.session.commit()

    store.edit(env.session, slaad.id, merged_into_id=ogre.id)
    result = store.apply_confirmed(env.session)
    env.session.commit()
    assert result["withdrawn"]["categories"] == 1
    assert env.session.get(Category, old_id) is None and slaad.applied_id is None
    assert _links(env, only_slaad) == [ogre.applied_id]
    assert _links(env, both) == [ogre.applied_id]  # the duplicate link is not doubled


def test_dropped_category_in_use_is_kept(env):
    env.scan()
    monsters = env.row("category", "monsters")
    group = env.row("category", "monsters/aberrations")
    nothic = env.row("category", "monsters/aberrations/nothic")
    ogre = env.row("category", "monsters/ogre")
    for row in (monsters, group, nothic, ogre):
        store.edit(env.session, row.id, status="confirmed")
    store.apply_confirmed(env.session)
    env.session.commit()
    nothic_cat, group_cat, ogre_cat = nothic.applied_id, group.applied_id, ogre.applied_id
    model = _link(env, nothic_cat)
    env.session.commit()

    for row in (group, nothic, ogre):
        store.edit(env.session, row.id, status="dropped")
    result = store.apply_confirmed(env.session)
    env.session.commit()
    assert result["withdrawn"]["categories"] == 2  # the unused group and ogre go
    assert env.session.get(Category, group_cat) is None and env.session.get(Category, ogre_cat) is None
    kept = env.session.get(Category, nothic_cat)
    assert kept is not None and nothic.applied_id == nothic_cat and _links(env, model) == [nothic_cat]
    assert kept.parent_id == monsters.applied_id  # re-parented past the deleted group
    assert [t["path"] for t in store.category_tree(env.session)] == ["Monsters"]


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
    store.edit(env.session, env.row("category", "monsters").id, status="confirmed")
    store.apply_confirmed(env.session)
    env.session.commit()
    rep = store.report(env.session, env.cfg)
    files = rep["curated_files"]
    assert (files["total"], files["with_nas_copy"], files["nas_copy_under_creator"]) == (6, 1, 1)
    assert files["by_set"] == {"Minis": {"total": 1, "with_nas_copy": 0}, "Monsters": {"total": 5, "with_nas_copy": 1}}
    assert rep["categories"]["confirmed"] == 1 and rep["categories"]["proposed"] == 7
    assert rep["categories"]["by_set"]["Monsters"] == {"confirmed": 1, "proposed": 6}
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
    assert list((env.cfg.data_dir / "backups").glob("haversack-*.db"))
    result = runner.invoke(cli_app, ["seed", "report", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    for text in ("with_nas_copy", "Monsters", "Minis", "aliases"):
        assert text in result.output
