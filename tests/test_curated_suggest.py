"""Curated candidates in the inbox: category, purchased and creator (NAS copy) suggestions."""

import pytest
from conftest import make_tree
from sqlalchemy import select

from haversack.archives.unpack import unpack_pending
from haversack.config import Config, CuratedConfig, InboxScope, RootConfig
from haversack.db.engine import init_db, session_factory
from haversack.db.models import Category, Creator, Model, ModelCategory, SeedProposal, Suggestion
from haversack.intake import actions
from haversack.intake.group import group_scope
from haversack.intake.rules import active_rules
from haversack.intake.suggest import source_ids, suggest_for
from haversack.scan.hasher import hash_pending
from haversack.scan.scanner import scan_root, sync_roots
from haversack.seed import store

BODY = b"behir-body-mesh" * 40
HEAD = b"behir-head-mesh" * 40
ROGUE = b"rogue-mesh-bytes" * 40
KNIGHT = b"knight-mesh-bytes" * 40
ARCHER = b"archer-mesh-bytes" * 40

CURATED = {
    "Curated/Monsters/Behir/Behir_Body.stl": BODY,
    "Curated/Monsters/Behir/Behir_Head.stl": HEAD,
    "Curated/Monsters/Aberrations/Nothic/nothic.stl": 110,
    "Curated/Monsters/Aberrations/Gauth/gauth.stl": 120,
    "Curated/Minis/Knight/knight.stl": KNIGHT,
    "Curated/Minis/Creator B/Rogue/rogue.stl": ROGUE,
    "Curated/Minis/Unknown Sculptor Patreon/Archer/archer.stl": ARCHER,  # a pattern name, no confirmed creator
    "Downloads/Thing/thing.stl": 130,  # in an inbox scope, but not curated
}
NAS = {
    "Creator A - 2021-03 - March/Behir/Behir_Body.stl": BODY,
    "Creator A - 2021-03 - March/Behir/Behir_Head.stl": HEAD,
    "Creator A - 2021-03 - March/Rogue/rogue.stl": ROGUE,
    "Unsorted/Knight/knight.stl": KNIGHT,
    "Creator A - 2021-03 - March/Archer/archer.stl": ARCHER,
}
CR = "miniatures/creatures"
AB = f"{CR}/aberrations"
NOTHIC = f"{AB}/nothic"
GAUTH = f"{AB}/gauth"
BEHIR_K = f"{CR}/monstrosities/behir"
HEROES = "miniatures/characters/heroes"
CURATED_SCOPE = InboxScope("cur", "Curated", purchased=True)
OTHER_SCOPE = InboxScope("cur", "Downloads")


class CuratedEnv:
    """A consolidated root (curated tree under `Curated`, other files under `Downloads`) and a library root."""

    def __init__(self, tmp_path, nas=None, purchased=True):
        self.cur = make_tree(tmp_path / "cur", CURATED)
        self.nas = make_tree(tmp_path / "nas", NAS if nas is None else nas)
        self.scope = InboxScope("cur", "Curated", purchased=purchased)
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
            inbox_scopes=[self.scope, OTHER_SCOPE],
        )
        self.engine = init_db(self.cfg)
        self.session = session_factory(self.engine)()
        sync_roots(self.session, self.cfg)
        for name in ("cur", "nas"):
            scan_root(self.session, self.cfg, name)
        unpack_pending(self.session, self.cfg)
        hash_pending(self.session, self.cfg, mode="all")
        self.session.add_all([Creator(name="Creator A"), Creator(name="Creator B")])  # confirmed by the scan
        self.session.commit()
        store.scan(self.session, self.cfg)
        self.session.commit()

    def row(self, key):
        return self.session.scalars(
            select(SeedProposal).where(SeedProposal.kind == "category", SeedProposal.key == key)).one()

    def confirm(self, *keys):
        for key in keys:
            store.edit(self.session, self.row(key).id, status="confirmed")
        self.session.commit()

    def confirm_all(self):
        self.confirm(*self.session.scalars(select(SeedProposal.key).where(SeedProposal.kind == "category")))

    def apply(self):
        store.apply_confirmed(self.session)
        self.session.commit()

    def group(self):
        for scope in (self.scope, OTHER_SCOPE):
            group_scope(self.session, self.cfg, scope)
        self.session.commit()

    def resuggest(self, config=...):
        rules = active_rules(self.session)
        for m in self.session.scalars(select(Model).where(Model.status == "candidate")).all():
            suggest_for(self.session, m, rules, config=self.cfg if config is ... else config)
        self.session.commit()

    def model(self, name):
        return self.session.scalars(select(Model).where(Model.name == name)).one()

    def pending(self, name):
        model = self.model(name)
        return {s.field: s for s in self.session.scalars(
            select(Suggestion).where(Suggestion.model_id == model.id, Suggestion.status == "pending"))}

    def category_of(self, name):
        s = self.pending(name).get("category")
        return s.value if s is not None else None

    def cat_id(self, key):
        return self.row(key).applied_id

    def ids(self):
        return source_ids(self.session, active_rules(self.session))

    def close(self):
        self.session.close()
        self.engine.dispose()


@pytest.fixture
def make_env(tmp_path):
    made = []

    def make(**kw):
        e = CuratedEnv(tmp_path / f"e{len(made)}", **kw)
        made.append(e)
        return e

    yield make
    for e in made:
        e.close()


def test_curated_candidate_gets_category_and_purchased(make_env):
    env = make_env()
    env.confirm_all()
    env.apply()
    env.group()
    ids = env.ids()
    pending = env.pending("Nothic")
    assert pending["category"].value == [env.cat_id(NOTHIC)]
    assert env.session.get(Category, pending["category"].value[0]).name == "Nothic"
    assert pending["category"].rule_id == ids["category_curated"]
    assert pending["category"].confidence == 0.8
    assert (pending["purchased"].value, pending["purchased"].rule_id) == (True, ids["purchased_curated"])
    assert env.category_of("Behir") == [env.cat_id(BEHIR_K)]
    assert env.category_of("Knight") == [env.cat_id(HEROES)]  # mapped by the keyword "knight"
    assert env.category_of("Rogue") == [env.cat_id(HEROES)]  # under an unmatched folder: tried on its own
    assert env.category_of("Archer") is None  # an Unsorted folder
    thing = env.pending("Thing")  # not under the curated prefix, in an unflagged scope
    assert "category" not in thing and "purchased" not in thing
    env.resuggest(config=None)  # without a config: no curated or purchased-scope suggestions
    pending = env.pending("Nothic")
    assert "purchased" not in pending
    # only the keyword one: "nothic" names both the creature and its family; the deeper one wins
    assert (pending["category"].value, pending["category"].rule_id) == ([env.cat_id(NOTHIC)], ids["category_keyword"])


def test_unconfirmed_proposals_never_suggest(make_env):
    env = make_env()
    env.apply()  # nothing confirmed: nothing written
    env.group()
    for name in ("Behir", "Nothic", "Gauth", "Knight"):
        assert env.category_of(name) is None
    env.confirm(CR, AB, GAUTH)
    env.resuggest()
    assert env.category_of("Gauth") is None  # confirmed but not yet applied: no Category id to suggest
    env.apply()
    env.resuggest()
    assert env.category_of("Gauth") == [env.cat_id(GAUTH)]
    assert env.category_of("Nothic") == [env.cat_id(AB)]  # creature proposed: its family
    assert env.category_of("Behir") == [env.cat_id(CR)]  # creature and family proposed: Creatures
    assert env.category_of("Knight") is None  # nothing confirmed above it
    env.confirm(NOTHIC)  # confirmed after the last apply: still no Category of its own
    env.resuggest()
    assert env.category_of("Nothic") == [env.cat_id(AB)]
    suggested = {v for s in env.session.scalars(select(Suggestion).where(
        Suggestion.field == "category", Suggestion.status == "pending")) for v in s.value}
    confirmed = {r.applied_id for r in env.session.scalars(
        select(SeedProposal).where(SeedProposal.status == "confirmed")) if r.applied_id is not None}
    assert suggested and suggested <= confirmed


def test_dropped_creature_falls_back_to_group(make_env):
    env = make_env()
    env.confirm_all()
    env.apply()
    nothic_cat = env.cat_id(NOTHIC)
    store.edit(env.session, env.row(NOTHIC).id, status="dropped")
    env.session.commit()
    env.group()  # dropped but not yet re-applied: its Category row still exists, and is never suggested
    assert env.category_of("Nothic") == [env.cat_id(AB)]
    env.apply()
    env.resuggest()
    assert env.session.get(Category, nothic_cat) is None
    assert env.category_of("Nothic") == [env.cat_id(AB)]
    store.edit(env.session, env.row(AB).id, status="dropped")
    env.session.commit()
    env.resuggest()
    assert env.category_of("Nothic") == [env.cat_id(CR)]  # the nearest confirmed ancestor


def test_merged_duplicate_maps_to_target(make_env):
    env = make_env()
    env.confirm_all()
    store.edit(env.session, env.row(GAUTH).id, merged_into_id=env.row(NOTHIC).id)
    env.session.commit()
    env.apply()
    env.group()
    assert env.category_of("Gauth") == [env.cat_id(NOTHIC)]


def test_creator_from_nas_copies_majority(make_env):
    env = make_env()
    env.apply()  # the two confirmed (existing) creators get their seed aliases
    env.group()
    ids = env.ids()
    behir = env.pending("Behir")["creator"]
    assert (behir.value, behir.rule_id, behir.confidence) == ("Creator A", ids["creator_hash_match"], 0.7)
    assert behir.explanation.startswith('Creator from NAS copies under "Creator A - 2021-03 - March" (2 of 2 files)')
    rogue = env.pending("Rogue")["creator"]  # an alias on the model's own path wins over its NAS copy
    assert rogue.value == "Creator B" and rogue.rule_id != ids["creator_hash_match"]
    assert "creator" not in env.pending("Knight")  # its NAS copy names no creator
    archer = env.pending("Archer")["creator"]  # a pattern name on its own path yields to the NAS copies' creator
    assert (archer.value, archer.rule_id) == ("Creator A", ids["creator_hash_match"])

    tie = make_env(nas={
        "Creator A - 2021-03 - March/Behir/Behir_Body.stl": BODY,
        "Creator B - 2021-04 - April/Behir/Behir_Head.stl": HEAD,
    })
    tie.apply()
    tie.group()
    assert "creator" not in tie.pending("Behir")  # 1 of 2 each: no strict majority


def test_purchased_only_for_flagged_scope(make_env):
    flagged = make_env()
    flagged.group()
    assert flagged.pending("Knight")["purchased"].value is True
    assert "purchased" not in flagged.pending("Thing")
    unflagged = make_env(purchased=False)
    unflagged.group()
    assert "purchased" not in unflagged.pending("Knight")


def test_undo_skips_links_to_categories_deleted_since(make_env):
    env = make_env()
    env.confirm_all()
    env.apply()
    env.group()
    model = env.model("Nothic")
    x, y = env.cat_id(NOTHIC), env.cat_id(AB)
    actions.set_field(env.session, [model.id], "category", [x], config=env.cfg)
    env.session.commit()
    actions.set_field(env.session, [model.id], "category", [y], config=env.cfg)
    env.session.commit()
    store.edit(env.session, env.row(NOTHIC).id, status="dropped")
    env.session.commit()
    env.apply()  # X is no longer used by any model: its Category goes
    assert env.session.get(Category, x) is None
    actions.undo_last(env.session)
    env.session.commit()
    links = env.session.scalars(select(ModelCategory.category_id).where(ModelCategory.model_id == model.id)).all()
    assert links == []


def _creator_row(env, key):
    return env.session.scalars(
        select(SeedProposal).where(SeedProposal.kind == "creator", SeedProposal.key == key)).one()


def test_dropped_seed_creator_stops_hash_matching(make_env):
    env = make_env(nas={
        "Creator C - 2021-05 - May/Behir/Behir_Body.stl": BODY,
        "Creator C - 2021-05 - May/Behir/Behir_Head.stl": HEAD,
    })
    env.session.add(SeedProposal(kind="creator", key="creator c", name="Creator C", status="confirmed",
                                 data={"spellings": ["Creator C"], "source": "pattern"}, edited=True))
    env.session.commit()
    env.apply()  # the seed creates Creator C
    env.group()
    assert env.pending("Behir")["creator"].value == "Creator C"
    store.edit(env.session, _creator_row(env, "creator c").id, status="dropped")
    env.session.commit()
    env.apply()  # its seed aliases go; the Creator row stays
    env.resuggest()
    assert "creator" not in env.pending("Behir")


def test_merged_seed_creator_hash_matches_target(make_env):
    env = make_env()
    env.apply()
    store.edit(env.session, _creator_row(env, "creator a").id, merged_into_id=_creator_row(env, "creator b").id)
    env.session.commit()
    env.apply()
    env.group()
    ids = env.ids()
    behir = env.pending("Behir")["creator"]
    assert (behir.value, behir.rule_id) == ("Creator B", ids["creator_hash_match"])


def _keyword_env(make_env, files, confirm=True):
    env = make_env()
    if files:
        make_tree(env.cur, files)
        scan_root(env.session, env.cfg, "cur")
        hash_pending(env.session, env.cfg, mode="all")
        env.session.commit()
    if confirm:
        env.confirm("miniatures", CR, f"{CR}/undead")
        env.apply()
    env.group()
    return env


def test_keyword_suggestion_for_downloads_candidate(make_env):
    env = _keyword_env(make_env, {"Downloads/Zombie Horde/zh.stl": 301})
    s = env.pending("Zombie Horde")["category"]
    assert s.value == [env.cat_id(f"{CR}/undead")]
    assert s.rule_id == env.ids()["category_keyword"] and s.confidence == 0.4
    assert s.explanation.startswith('Category "Undead" from the word "zombie"')
    env.resuggest(config=None)
    assert env.category_of("Zombie Horde") == [env.cat_id(f"{CR}/undead")]


def test_keyword_never_uses_ancestors(make_env):
    env = _keyword_env(make_env, {"Downloads/Zombie Release/Dragon Rider/k.stl": 302})
    assert env.category_of("Dragon Rider") is None


def test_keyword_unconfirmed_never_suggests(make_env):
    env = _keyword_env(make_env, {"Downloads/Zombie Horde/zh.stl": 301}, confirm=False)
    assert env.category_of("Zombie Horde") is None


def test_curated_beats_keyword(make_env):
    env = make_env()
    env.confirm_all()
    env.apply()
    env.group()
    s = env.pending("Nothic")["category"]
    assert s.rule_id == env.ids()["category_curated"]


def _skeleton_creature(env):
    undead = env.row(f"{CR}/undead")
    skeleton = store.add_category(env.session, "Skeleton", undead.id)
    store.edit(env.session, skeleton.id, add_keyword="skeleton")
    env.session.commit()
    env.apply()
    return skeleton


def test_keyword_tie_on_one_chain_picks_the_deepest(make_env):
    env = _keyword_env(make_env, {"Downloads/Skeleton Archers/sa.stl": 303}, confirm=True)
    skeleton = _skeleton_creature(env)
    env.resuggest()
    s = env.pending("Skeleton Archers")["category"]
    assert s.value == [skeleton.applied_id]
    assert s.explanation.startswith('Category "Skeleton" from the word "skeleton"')


def test_keyword_tie_across_unrelated_categories_gives_none(make_env):
    env = _keyword_env(make_env, {"Downloads/Owlbear Zombie/oz.stl": 304}, confirm=True)
    env.confirm(f"{CR}/monstrosities")
    env.apply()
    env.resuggest()
    assert env.category_of("Owlbear Zombie") is None


def test_keyword_tie_with_unconfirmed_creature_never_suggests_it(make_env):
    env = _keyword_env(make_env, {"Downloads/Skeleton Archers/sa.stl": 303}, confirm=True)
    skeleton = _skeleton_creature(env)
    store.edit(env.session, skeleton.id, status="proposed")
    env.session.commit()
    env.apply()
    env.resuggest()
    assert env.category_of("Skeleton Archers") == [env.cat_id(f"{CR}/undead")]
