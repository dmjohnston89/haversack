"""Grouping indexed files into candidate Models / Variants / VariantFiles (spec 8.3)."""

import io
import zipfile

import pytest
from conftest import make_tree
from sqlalchemy import func, select

from haversack.archives.unpack import unpack_pending
from haversack.config import Config, InboxScope, RootConfig, load_config
from haversack.db.engine import init_db, session_factory
from haversack.db.models import Location, Model, Rule, Suggestion, Variant, VariantFile
from haversack.intake.group import group_scope
from haversack.scan.hasher import hash_pending
from haversack.scan.scanner import scan_root, sync_roots

SCOPE = InboxScope("imp")


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


class Env:
    def __init__(self, tmp_path):
        self.src = tmp_path / "root"
        self.src.mkdir()
        self.cfg = Config(
            data_dir=tmp_path / "data",
            roots=[RootConfig(name="imp", path=self.src, kind="import", priority=50)],
            leftover_patterns=["_cleanup/**"],
            min_dup_size=0,
            min_free_bytes=0,
        )
        self.engine = init_db(self.cfg)
        self.session = session_factory(self.engine)()

    def add(self, files: dict):
        make_tree(self.src, files)
        return self

    def index(self):
        sync_roots(self.session, self.cfg)
        scan_root(self.session, self.cfg, "imp")
        unpack_pending(self.session, self.cfg)
        hash_pending(self.session, self.cfg, mode="all")
        return self

    def group(self, scope=SCOPE):
        return group_scope(self.session, self.cfg, scope)

    def models(self):
        return self.session.scalars(select(Model).order_by(Model.id)).all()

    def variants(self, model):
        return self.session.scalars(select(Variant).where(Variant.model_id == model.id).order_by(Variant.id)).all()

    def vfiles(self, model):
        return self.session.scalars(
            select(VariantFile).join(Variant, Variant.id == VariantFile.variant_id).where(Variant.model_id == model.id)
        ).all()

    def suggestion(self, model, field):
        return self.session.scalars(
            select(Suggestion).where(Suggestion.model_id == model.id, Suggestion.field == field, Suggestion.status == "pending")
        ).one()

    def counts(self):
        return tuple(
            self.session.scalar(select(func.count()).select_from(t)) for t in (Model, Variant, VariantFile, Suggestion)
        )


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.session.close()
    e.engine.dispose()


def test_behir_two_variants(env):
    env.add({
        "Behir/Supported/STL_Behir_Body_v02_Supported.stl": 100,
        "Behir/Unsupported/Behir_Body_v02_Unsupported.stl": 120,
    }).index()
    stats = env.group()
    (model,) = env.models()
    assert model.name == "Behir" and model.status == "candidate"
    assert model.scope_key == "imp||behir"
    assert sorted(v.support for v in env.variants(model)) == ["presupported", "unsupported"]
    assert stats.candidates_new == 1 and stats.files_grouped == 2
    assert {vf.part for vf in env.vfiles(model)} == {"Body"}
    assert {vf.format for vf in env.vfiles(model)} == {"stl"}


def test_unmarked_file_support_unknown(env):
    env.add({"Ogre/Ogre.stl": 100}).index()
    env.group()
    (model,) = env.models()
    (variant,) = env.variants(model)
    assert (variant.support, variant.scale_mm, variant.edition) == ("unknown", None, "full")


def test_filename_stem_model_when_no_name_segment(env):
    env.add({"new/Goblin_Archer_32mm.stl": 100}).index()
    env.group()
    (model,) = env.models()
    assert model.name == "Goblin Archer"
    assert model.scope_key == "imp||goblin archer"
    (variant,) = env.variants(model)
    assert variant.scale_mm == 32
    name = env.suggestion(model, "name")
    assert name.value == "Goblin Archer" and name.confidence == 0.5
    assert model.confidence == pytest.approx(0.45)  # no creator: name confidence x 0.9


def test_creator_alias_and_release(env):
    env.session.add(Rule(
        kind="creator_alias",
        payload={"name": "alias-bestiarum", "pattern": "Bestiarum", "pattern_type": "prefix",
                 "creator": "Bestiarum Miniatures"},
        origin="correction",
    ))
    env.session.commit()
    env.add({"Bestiarum 2021-10 - Skragoths/Skragoth Warrior/Warrior.stl": 100}).index()
    env.group()
    (model,) = env.models()
    assert model.name == "Skragoth Warrior"
    creator = env.suggestion(model, "creator")
    assert creator.value == "Bestiarum Miniatures" and creator.confidence == 0.9
    assert "Bestiarum 2021-10 - Skragoths" in creator.explanation
    release = env.suggestion(model, "release")
    assert release.value == {"title": "Skragoths", "date": "2021-10"} and release.confidence == 0.7
    assert model.confidence == pytest.approx(0.8)  # min(name 0.8, creator 0.9)


def test_archive_members_grouped(env):
    env.add({"Packs/Lich Pack.zip": _zip_bytes({"Lich/Lich_Body.stl": b"b" * 80, "Lich/Lich_Base.stl": b"a" * 90})})
    env.index()
    assert env.session.scalar(select(func.count()).select_from(Location).where(Location.member_path.is_not(None))) == 2
    env.group()
    (model,) = env.models()
    assert model.name == "Lich"
    assert sorted(vf.part for vf in env.vfiles(model)) == ["Base", "Body"]
    assert all(env.session.get(Location, vf.location_id).member_path for vf in env.vfiles(model))


def test_same_hash_one_variant_file(env):
    env.add({"Wyrm/Supported/Wyrm.stl": b"same bytes" * 10, "Wyrm/STL/Wyrm.stl": b"same bytes" * 10}).index()
    stats = env.group()
    (model,) = env.models()
    assert len(env.vfiles(model)) == 1 and stats.files_grouped == 1


def test_leftover_copy_skipped(env):
    env.add({"Golem/Golem.stl": b"golem" * 20, "_cleanup/Golem/Golem.stl": b"golem" * 20}).index()
    stats = env.group()
    assert stats.skipped_leftover == 1
    (model,) = env.models()
    (vf,) = env.vfiles(model)
    assert not env.session.get(Location, vf.location_id).is_leftover


def test_leftover_only_copy_still_grouped(env):
    env.add({"_cleanup/Imp/Imp.stl": 100}).index()
    stats = env.group()
    assert stats.skipped_leftover == 0
    assert [m.name for m in env.models()] == ["Imp"]


def test_regroup_idempotent(env):
    env.add({
        "Behir/Supported/Behir_Body_Supported.stl": 100,
        "Behir/Behir.png": 50,
        "new/Goblin_Archer_32mm.stl": 110,
        "Packs/Lich.zip": _zip_bytes({"Lich_Body.stl": b"b" * 80}),
    }).index()
    first = env.group()
    assert first.candidates_new == 3
    before = env.counts()
    second = env.group()
    assert (second.candidates_new, second.candidates_updated, second.files_grouped) == (0, 0, 0)
    assert env.counts() == before


def test_new_file_updates_candidate_in_place(env):
    env.add({"Behir/Behir_Body.stl": 100}).index()
    env.group()
    env.add({"Behir/Behir_Head.stl": 120}).index()
    stats = env.group()
    assert (stats.candidates_new, stats.candidates_updated, stats.files_grouped) == (0, 1, 1)
    (model,) = env.models()
    assert sorted(vf.part for vf in env.vfiles(model)) == ["Body", "Head"]
    assert env.session.scalar(select(func.count()).select_from(Suggestion).where(
        Suggestion.model_id == model.id, Suggestion.field == "name", Suggestion.status == "pending")) == 1


def test_vanished_file_keeps_variant_file(env):
    env.add({"Behir/Behir_Body.stl": 100, "Behir/Behir_Head.stl": 120}).index()
    env.group()
    (env.src / "Behir" / "Behir_Head.stl").unlink()
    env.index()
    env.group()
    (model,) = env.models()
    vfs = env.vfiles(model)
    assert len(vfs) == 2
    assert sorted(env.session.get(Location, vf.location_id).missing for vf in vfs) == [False, True]


def test_accepted_model_untouched_and_add_files_suggested(env):
    env.add({"Behir/Behir_Body.stl": 100}).index()
    env.group()
    (model,) = env.models()
    model.status = "accepted"
    env.session.commit()
    before = sorted((vf.variant_id, vf.file_id, vf.part) for vf in env.vfiles(model))
    pending_before = env.session.scalars(select(Suggestion).where(Suggestion.status == "pending")).all()
    env.add({"Behir/Behir_Head.stl": 120}).index()
    stats = env.group()
    assert stats.add_file_suggestions == 1 and stats.candidates_new == 0
    assert sorted((vf.variant_id, vf.file_id, vf.part) for vf in env.vfiles(model)) == before
    new_loc = env.session.scalars(select(Location).where(Location.rel_path == "Behir/Behir_Head.stl")).one()
    add = env.suggestion(model, "add_files")
    assert add.value["file_ids"] == [new_loc.file_id]
    assert add.rule_id is not None and "Behir" in add.explanation
    assert env.session.scalars(select(Suggestion).where(Suggestion.status == "pending", Suggestion.field != "add_files")).all() == pending_before
    # A rerun keeps one pending add_files suggestion; a further new file replaces it.
    env.group()
    assert env.session.scalar(select(func.count()).select_from(Suggestion).where(Suggestion.field == "add_files")) == 1
    env.add({"Behir/Behir_Tail.stl": 130}).index()
    assert env.group().add_file_suggestions == 1
    add = env.suggestion(model, "add_files")
    assert len(add.value["file_ids"]) == 2
    assert env.session.scalar(select(func.count()).select_from(Suggestion).where(
        Suggestion.field == "add_files", Suggestion.status == "superseded")) == 1


def test_ignored_model_left_alone(env):
    env.add({"Behir/Behir_Body.stl": 100}).index()
    env.group()
    (model,) = env.models()
    model.status = "ignored"
    env.session.commit()
    before = env.counts()
    env.add({"Behir/Behir_Head.stl": 120}).index()
    stats = env.group()
    assert (stats.candidates_new, stats.add_file_suggestions, stats.files_grouped) == (0, 0, 0)
    assert env.counts() == before


def test_images_feed_thumbnail_only(env):
    env.add({
        "Behir/Behir.stl": 100,
        "Behir/small.png": 10,
        "Behir/Renders/big.jpg": 300,
        "Promo/poster.png": 500,
    }).index()
    env.group()
    (model,) = env.models()  # images alone never make a model
    assert {vf.format for vf in env.vfiles(model)} == {"stl"}
    big = env.session.scalars(select(Location).where(Location.rel_path == "Behir/Renders/big.jpg")).one()
    thumb = env.suggestion(model, "thumbnail")
    assert thumb.value == big.file_id and thumb.confidence == 0.6
    assert "big.jpg" in thumb.explanation


def test_scope_prefix_limits_and_is_not_a_name(env):
    env.add({"Downloads/Goblin.stl": 100, "Other/Orc/Orc.stl": 120}).index()
    env.group(InboxScope("imp", "Downloads"))
    assert [(m.name, m.scope_key) for m in env.models()] == [("Goblin", "imp/Downloads||goblin")]


def test_suggestion_explanations_have_rule_ids(env):
    env.add({
        "Behir/Supported/Behir_Body_Supported.stl": 100,
        "Behir/Behir.png": 50,
        "Hydra/Hydra.lys": 80,
        "new/Goblin_Archer.stl": 110,
    }).index()
    env.group()
    suggestions = env.session.scalars(select(Suggestion)).all()
    assert {s.field for s in suggestions} >= {"name", "print_type", "thumbnail"}
    for s in suggestions:
        assert s.explanation and s.rule_id is not None, (s.field, s.explanation)
        assert env.session.get(Rule, s.rule_id) is not None
    behir = env.session.scalars(select(Model).where(Model.name == "Behir")).one()
    name = env.suggestion(behir, "name")
    assert name.explanation == 'Name from folder "Behir" (rule normalize/name-segment)'
    assert env.suggestion(behir, "print_type").value == "resin"
    hydra = env.session.scalars(select(Model).where(Model.name == "Hydra")).one()
    assert env.suggestion(hydra, "print_type").value == "resin"
    goblin = env.session.scalars(select(Model).where(Model.name == "Goblin Archer")).one()
    either = env.suggestion(goblin, "print_type")
    assert (either.value, either.confidence) == ("either", 0.5)


# ---------------------------------------------------------------- config


def _toml(tmp_path, body):
    f = tmp_path / "haversack.toml"
    f.write_text(body)
    return f


ROOTS = '''
[[roots]]
name = "dl"
path = "dl"
kind = "consolidated"

[[roots]]
name = "imp"
path = "imp"
kind = "import"
'''


def test_inbox_scopes_config(tmp_path):
    cfg = load_config(_toml(tmp_path, ROOTS + '[[inbox.scopes]]\nroot = "dl"\nprefix = "Downloads/"\n'))
    assert cfg.inbox_scopes == [InboxScope("dl", "Downloads")]
    assert cfg.all_inbox_scopes() == [InboxScope("dl", "Downloads"), InboxScope("imp", "")]


def test_inbox_scope_unknown_root_rejected(tmp_path):
    with pytest.raises(ValueError, match="nowhere"):
        load_config(_toml(tmp_path, ROOTS + '[[inbox.scopes]]\nroot = "nowhere"\n'))


# ---------------------------------------------------------------- worker


def _jobs(env, kind):
    from haversack.db.models import Job

    env.session.expire_all()
    return env.session.scalars(select(Job).where(Job.kind == kind).order_by(Job.id)).all()


def test_scan_hash_group_pipeline_full_hashes_scoped_files(env):
    """A unique scoped file (no size twin) and its image get a File and are grouped, through the worker."""
    from haversack.jobs.queue import enqueue
    from haversack.jobs.worker import run_worker

    env.add({"Behir/Behir_Body.stl": 100, "Behir/render.png": 40})
    enqueue(env.session, "scan", {"root": "imp"})
    run_worker(env.cfg, once=True)
    (group,) = _jobs(env, "group")
    assert group.status == "done" and group.payload == {"trigger": "hash"}
    assert group.progress["candidates_new"] == 1
    assert group.progress["scopes"] == [{"root": "imp", "prefix": "", "candidates_new": 1, "candidates_updated": 0,
                                         "files_grouped": 1, "add_file_suggestions": 0, "skipped_leftover": 0,
                                         "skipped_unnamed": 0}]
    (model,) = env.models()
    assert model.name == "Behir"
    png = env.session.scalars(select(Location).where(Location.rel_path == "Behir/render.png")).one()
    assert png.file_id is not None and env.suggestion(model, "thumbnail").value == png.file_id


def test_library_root_stays_candidates_mode(tmp_path):
    from haversack.jobs.queue import enqueue
    from haversack.jobs.worker import run_worker

    lib = make_tree(tmp_path / "lib", {"Orc/Orc.stl": 100})
    imp = make_tree(tmp_path / "imp", {"Elf/Elf.stl": 120})
    cfg = Config(data_dir=tmp_path / "data", leftover_patterns=[], min_dup_size=0, roots=[
        RootConfig(name="lib", path=lib, kind="library"), RootConfig(name="imp", path=imp, kind="import")])
    engine = init_db(cfg)
    session = session_factory(engine)()
    try:
        enqueue(session, "scan", {"root": "lib"})
        enqueue(session, "scan", {"root": "imp"})
        run_worker(cfg, once=True)
        locs = {loc.rel_path: loc.file_id for loc in session.scalars(select(Location))}
        assert locs["Orc/Orc.stl"] is None and locs["Elf/Elf.stl"] is not None
    finally:
        session.close()
        engine.dispose()


def test_hash_without_in_scope_work_does_not_group(env):
    from haversack.jobs.queue import enqueue
    from haversack.jobs.worker import run_worker

    env.add({"Behir/Behir_Body.stl": 100})
    enqueue(env.session, "scan", {"root": "imp"})
    run_worker(env.cfg, once=True)
    assert len(_jobs(env, "group")) == 1
    enqueue(env.session, "hash", {"mode": "candidates"})  # nothing new in scope
    run_worker(env.cfg, once=True)
    assert len(_jobs(env, "group")) == 1


def test_manual_group_job_full_hashes_first(env):
    from haversack.jobs.queue import enqueue
    from haversack.jobs.worker import run_worker

    env.add({"Behir/Behir_Body.stl": 100})
    sync_roots(env.session, env.cfg)
    scan_root(env.session, env.cfg, "imp")  # scanned, never hashed
    enqueue(env.session, "group", {})
    run_worker(env.cfg, once=True)
    (group,) = _jobs(env, "group")
    assert group.status == "done" and group.progress["candidates_new"] == 1


def test_hash_job_without_scopes_does_not_group(tmp_path):
    from haversack.db.models import Job
    from haversack.jobs.queue import enqueue
    from haversack.jobs.worker import run_worker

    src = make_tree(tmp_path / "lib", {"a.stl": 100})
    cfg = Config(data_dir=tmp_path / "data", roots=[RootConfig(name="lib", path=src, kind="library")],
                 leftover_patterns=[])
    engine = init_db(cfg)
    session = session_factory(engine)()
    try:
        enqueue(session, "hash", {"mode": "all"})
        run_worker(cfg, once=True)
        assert session.scalars(select(Job).where(Job.kind == "group")).all() == []
    finally:
        session.close()
        engine.dispose()


# ---------------------------------------------------------------- review fixes


def test_prefix_keeps_same_named_models_apart(env):
    env.add({"Pack1/Goblin/x.stl": 100, "Pack2/Goblin/y.stl": 120}).index()
    env.group()
    assert sorted(m.scope_key for m in env.models()) == ["imp|pack1|goblin", "imp|pack2|goblin"]


def test_noise_folders_do_not_split_a_model(env):
    env.add({"Heroes/Behir/Supported/Behir_Supported.stl": 100,
             "Heroes/Behir/Unsupported/Behir_Unsupported.stl": 120}).index()
    env.group()
    (model,) = env.models()
    assert model.scope_key == "imp||behir"  # the "Heroes" bucket is not part of the key


def test_rejected_suggestion_not_resurrected(env):
    env.add({"Behir/Behir_Body.stl": 100}).index()
    env.group()
    (model,) = env.models()
    name = env.suggestion(model, "name")
    name.status = "rejected"
    env.session.commit()
    env.add({"Behir/Behir_Head.stl": 120}).index()
    assert env.group().candidates_updated == 1  # suggestions re-run
    assert env.session.scalars(select(Suggestion).where(
        Suggestion.model_id == model.id, Suggestion.field == "name", Suggestion.status == "pending")).all() == []


def test_rejected_add_files_not_resurrected(env):
    env.add({"Behir/Behir_Body.stl": 100}).index()
    env.group()
    (model,) = env.models()
    model.status = "accepted"
    env.session.commit()
    env.add({"Behir/Behir_Head.stl": 120}).index()
    env.group()
    env.suggestion(model, "add_files").status = "rejected"
    env.session.commit()
    assert env.group().add_file_suggestions == 0
    assert env.session.scalars(select(Suggestion).where(
        Suggestion.field == "add_files", Suggestion.status == "pending")).all() == []


def test_two_scopes_on_one_root_stay_apart(env):
    env.add({"Downloads/Behir/Behir_Body.stl": 100, "Other/Behir/Behir_Body2.stl": 120}).index()
    a, b = InboxScope("imp", "Downloads"), InboxScope("imp", "Other")
    env.group(a)
    env.group(b)
    models = env.models()
    assert sorted(m.scope_key for m in models) == ["imp/Downloads||behir", "imp/Other||behir"]
    models[0].status = "accepted"
    env.session.commit()
    env.add({"Downloads/Behir/Behir_Head.stl": 130, "Other/Behir/Behir_Head2.stl": 140}).index()
    for _ in range(2):
        env.group(a)
        env.group(b)
    after = env.counts()
    env.group(a)
    env.group(b)
    assert env.counts() == after
    assert env.session.scalar(select(func.count()).select_from(Suggestion).where(Suggestion.field == "add_files")) == 1
    assert len(env.vfiles(models[1])) == 2  # the candidate in the other scope took its own new file only


def test_stale_add_files_withdrawn(env):
    env.add({"Behir/Behir_Body.stl": 100}).index()
    env.group()
    (model,) = env.models()
    model.status = "accepted"
    env.session.commit()
    env.add({"Behir/Behir_Head.stl": 120}).index()
    env.group()
    (env.src / "Behir" / "Behir_Head.stl").unlink()
    env.index()
    env.group()
    assert env.session.scalars(select(Suggestion.status).where(Suggestion.field == "add_files")).all() == ["superseded"]


def test_unnamed_file_skipped(env):
    env.add({"___.stl": 100}).index()
    stats = env.group()
    assert stats.skipped_unnamed == 1 and env.models() == []


def test_disabled_builtin_still_gives_rule_id(env):
    rule = env.session.scalars(select(Rule).where(Rule.kind == "normalize", Rule.origin == "builtin")).all()
    (name_rule,) = [r for r in rule if r.payload["name"] == "name-segment"]
    name_rule.enabled = False
    env.session.commit()
    env.add({"Behir/Behir_Body.stl": 100}).index()
    env.group()
    (model,) = env.models()
    assert env.suggestion(model, "name").rule_id == name_rule.id


def test_scope_prefix_folders_skipped_for_suggestions(env):
    env.add({"Zed Patreon/Orc/Orc.stl": 100}).index()
    env.group(InboxScope("imp", "Zed Patreon"))
    (model,) = env.models()
    assert model.scope_key == "imp/Zed Patreon||orc"
    assert env.session.scalars(select(Suggestion).where(Suggestion.field == "creator")).all() == []


# ---------------------------------------------------------------- model boundary (round 2)


def test_same_name_nesting_is_one_model(env):
    env.add({"Goblin/Goblin.stl": 100, "Goblin/Goblin/Goblin_Head.stl": 120}).index()
    env.group()
    (model,) = env.models()
    assert model.scope_key == "imp||goblin" and len(env.vfiles(model)) == 2


def test_same_name_archive_is_one_model(env):
    env.add({"Behir/Behir_Body.stl": 100, "Behir/Behir.zip": _zip_bytes({"Behir/Behir_Head.stl": b"h" * 90})}).index()
    env.group()
    (model,) = env.models()
    assert model.scope_key == "imp||behir"
    assert sorted(vf.part for vf in env.vfiles(model)) == ["Body", "Head"]


def test_variant_folders_join_the_model(env):
    env.add({"Behir/Behir Supported/x.stl": 100, "Behir/Behir 32mm/y.stl": 110, "Behir/z.stl": 120,
             "Wyvern 32mm Supported/w.stl": 130}).index()
    env.group()
    behir, wyvern = sorted(env.models(), key=lambda m: m.name)
    assert (behir.name, behir.scope_key) == ("Behir", "imp||behir")
    assert sorted(((v.support, v.scale_mm) for v in env.variants(behir)), key=lambda t: (t[0], t[1] or 0)) == [
        ("presupported", None), ("unknown", None), ("unknown", 32)]
    assert len(env.vfiles(behir)) == 3
    assert (wyvern.name, wyvern.scope_key) == ("Wyvern", "imp||wyvern")
    assert env.suggestion(wyvern, "name").value == "Wyvern"


def test_part_folders_join_the_model(env):
    env.add({"Behir/Body/b.stl": 100, "Behir/Head/h.stl": 110, "Behir/Left Arm/Behir_Weapon.stl": 120}).index()
    env.group()
    (model,) = env.models()
    assert model.name == "Behir"
    assert sorted(vf.part for vf in env.vfiles(model)) == ["Body", "Head", "Weapon"]  # file name wins


def test_manual_group_job_unpacks_already_indexed_archive(env):
    """An archive scanned before unpacking existed is unpacked, hashed and grouped by a manual group run."""
    from haversack.jobs.queue import enqueue
    from haversack.jobs.worker import run_worker

    (env.src / "Behir.zip").write_bytes(_zip_bytes({"Behir/Behir_Body.stl": b"b" * 100}))
    sync_roots(env.session, env.cfg)
    scan_root(env.session, env.cfg, "imp")  # indexed, never unpacked
    enqueue(env.session, "group", {})  # what POST /api/inbox/regroup queues
    run_worker(env.cfg, once=True)
    group = _jobs(env, "group")[0]
    assert group.status == "done" and group.progress["candidates_new"] == 1
    (model,) = env.models()
    assert model.name == "Behir"
    assert [vf.location_id for vf in env.vfiles(model)] == [
        env.session.scalars(select(Location.id).where(Location.member_path == "Behir/Behir_Body.stl")).one()
    ]


def test_model_accepted_between_batches_gets_add_files_not_attach(env, monkeypatch):
    """A long group run re-reads each batch's models: one accepted meanwhile (another session) is not edited."""
    from haversack.intake import actions, group as group_mod

    env.add({"Zorn/Zorn_Body.stl": 100}).index()
    env.group()
    (zorn,) = env.models()
    before = sorted(vf.file_id for vf in env.vfiles(zorn))
    env.add({"Behir/Behir_Body.stl": 110, "Zorn/Zorn_Head.stl": 120}).index()
    monkeypatch.setattr(group_mod, "COMMIT_EVERY_MODELS", 1)
    other = session_factory(env.engine)()
    accepted = []

    def between_batches(_stats):
        if not accepted:  # after the first batch ("behir") is committed
            actions.accept(other, [zorn.id])
            other.commit()
            accepted.append(True)

    try:
        stats = group_scope(env.session, env.cfg, SCOPE, progress=between_batches)
    finally:
        other.close()
    env.session.expire_all()
    assert accepted and env.session.get(Model, zorn.id).status == "accepted"
    assert sorted(vf.file_id for vf in env.vfiles(zorn)) == before  # nothing attached to the accepted model
    assert stats.add_file_suggestions == 1 and stats.candidates_updated == 0
    head = env.session.scalars(select(Location).where(Location.rel_path == "Zorn/Zorn_Head.stl")).one()
    assert env.suggestion(zorn, "add_files").value["file_ids"] == [head.file_id]


def test_group_pauses_between_batches(env, monkeypatch):
    """The write lock is left free between batches (not after the last one), so owner actions get in."""
    from haversack.intake import group as group_mod

    env.add({"Alpha/Alpha.stl": 100, "Bravo/Bravo.stl": 110, "Charlie/Charlie.stl": 120}).index()
    monkeypatch.setattr(group_mod, "COMMIT_EVERY_MODELS", 1)
    pauses = []
    monkeypatch.setattr(group_mod, "sleep", pauses.append)
    assert env.group().candidates_new == 3
    assert pauses == [group_mod.BATCH_PAUSE_SECONDS] * 2 and group_mod.BATCH_PAUSE_SECONDS >= 0.1


def test_junk_archive_members_not_grouped(env):
    env.add({"Ogre.zip": _zip_bytes({
        "__MACOSX/Ogre/._ogre.stl": b"j" * 20, "Ogre/._ogre.stl": b"k" * 20, "Ogre/ogre.stl": b"o" * 50,
    })}).index()
    env.group()
    (model,) = env.models()
    assert model.name == "Ogre"
    (vf,) = env.vfiles(model)
    assert env.session.get(Location, vf.location_id).member_path == "Ogre/ogre.stl"


def test_group_ignores_junk_locations_already_indexed(env):
    env.add({"Ogre.zip": _zip_bytes({"Ogre/ogre.stl": b"o" * 50})}).index()
    arc = env.session.scalars(select(Location).where(Location.member_path.is_(None))).one()
    good = env.session.scalars(select(Location).where(Location.member_path.is_not(None))).one()
    env.session.add(Location(
        root_id=arc.root_id, rel_path=arc.rel_path, member_path="__MACOSX/Ogre/._ogre.stl",
        archive_location_id=arc.id, size=20, mtime_ns=0, ext="stl", kind="mesh", missing=False,
        file_id=good.file_id, priority=arc.priority + 1,
    ))
    env.session.commit()
    env.group()
    (model,) = env.models()
    (vf,) = env.vfiles(model)
    assert vf.location_id == good.id


def test_left_right_folders_are_parts(env):
    env.add({"Goose/LEFT/l.stl": 100, "Goose/RIGHT/r.stl": 110, "Goose/goose.stl": 120}).index()
    env.group()
    (model,) = env.models()
    assert model.name == "Goose"
    assert {vf.part for vf in env.vfiles(model)} == {"Left", "Right", None}


def test_no_support_folder_sets_unsupported(env):
    env.add({"Dragon/No Support/d.stl": 100}).index()
    env.group()
    (model,) = env.models()
    assert model.name == "Dragon"
    assert [v.support for v in env.variants(model)] == ["unsupported"]


def test_presupport_folder_sets_presupported(env):
    env.add({"Dragon/Presupport/d.stl": 100}).index()
    env.group()
    (model,) = env.models()
    assert model.name == "Dragon"
    assert [v.support for v in env.variants(model)] == ["presupported"]


def test_leading_noise_phrase_dropped_from_name(env):
    env.add({"3MF File - Porch Goose/goose.3mf": 100}).index()
    env.group()
    (model,) = env.models()
    assert model.name == "Porch Goose"
    assert model.scope_key == "imp||porch goose"


def test_new_noise_folders_never_name_a_model(env):
    env.add({"Dragon/Print Ready/Lychee Slicer/3MF Files/d.3mf": 100, "Dragon/STL File/d.stl": 90}).index()
    env.group()
    (model,) = env.models()
    assert model.name == "Dragon"
