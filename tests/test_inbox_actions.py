"""Review-inbox actions, undo, rule learning and accept/fix statistics (spec 8.5)."""

import pytest
from sqlalchemy import func, select

from haversack.db.models import (
    Category, Correction, Creator, CreatorAlias, InboxBatch, Location, Model, ModelCategory, Release, Rule, Suggestion,
    Variant, VariantFile,
)
from haversack.intake import actions
from haversack.intake.actions import ActionError
from haversack.intake.stats import inbox_stats
from test_intake_group import Env


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.session.close()
    e.engine.dispose()


def _model(env, name):
    return env.session.scalars(select(Model).where(Model.name == name)).one()


def _pending(env, model):
    return {
        s.field: s
        for s in env.session.scalars(
            select(Suggestion).where(Suggestion.model_id == model.id, Suggestion.status == "pending")
        )
    }


def _dump(env):
    """Full row dumps of the inbox tables, for exact before/after comparison."""
    env.session.expire_all()
    out = {}
    for cls in (Model, Variant, VariantFile, Suggestion):
        t = cls.__table__
        out[t.name] = [tuple(r) for r in env.session.execute(select(t).order_by(t.c.id))]
    return out


def _path(env, vf):
    return env.session.get(Location, vf.location_id).rel_path


def _commit(env, result):
    env.session.commit()
    return result


def _bestiarum(env):
    env.session.add(Rule(
        kind="creator_alias",
        payload={"name": "alias-bestiarum", "pattern": "Bestiarum", "pattern_type": "prefix",
                 "creator": "Bestiarum Miniatures"},
        origin="correction",
    ))
    env.session.commit()


def test_accept_applies_suggestions(env):
    _bestiarum(env)
    env.add({
        "Bestiarum 2021-10 - Skragoths/Skragoth Warrior/Warrior.stl": 100,
        "Bestiarum 2021-10 - Skragoths/Skragoth Warrior/Skragoth Warrior.png": 30,
    }).index().group()
    model = _model(env, "Skragoth Warrior")
    pending = _pending(env, model)
    assert {"name", "creator", "release", "print_type", "thumbnail"} <= set(pending)
    batch = _commit(env, actions.accept(env.session, [model.id]))
    env.session.refresh(model)
    assert model.status == "accepted"
    assert env.session.get(Creator, model.creator_id).name == "Bestiarum Miniatures"
    release = env.session.get(Release, model.release_id)
    assert (release.title, release.date_hint, release.creator_id) == ("Skragoths", "2021-10", model.creator_id)
    assert model.print_type == "either"
    assert model.thumbnail_file_id == pending["thumbnail"].value
    assert _pending(env, model) == {}
    assert {s.status for s in pending.values()} == {"accepted"}
    corrections = env.session.scalars(select(Correction).where(Correction.batch_id == batch)).all()
    assert {c.field for c in corrections} >= {"name", "creator", "release", None}


def test_accept_keeps_pinned_fields(env):
    env.add({"Behir/Behir_Body.stl": 100}).index().group()
    model = _model(env, "Behir")
    actions.set_field(env.session, [model.id], "name", "Behir the Great")
    actions.accept(env.session, [model.id])
    env.session.commit()
    assert (model.name, model.status) == ("Behir the Great", "accepted")
    with pytest.raises(ActionError):
        actions.accept(env.session, [model.id])  # already accepted


def test_set_field_pins_and_supersedes(env):
    env.add({"Behir/Behir_Body.stl": 100}).index().group()
    model = _model(env, "Behir")
    name = _pending(env, model)["name"]
    actions.set_field(env.session, [model.id], "name", "Big Behir")
    actions.set_field(env.session, [model.id], "creator", "Synthetic Sculpts")
    actions.set_field(env.session, [model.id], "tags", ["dragon", " blue ", "dragon"])
    env.session.commit()
    assert model.name == "Big Behir"
    assert set(model.pinned_fields) == {"name", "creator", "tags"}
    assert name.status == "superseded"
    assert "name" not in _pending(env, model)
    assert env.session.get(Creator, model.creator_id).name == "Synthetic Sculpts"
    assert actions.model_tags(env.session, model.id) == ["dragon", "blue"]
    # a regroup keeps the owner's values
    env.add({"Behir/Behir_Head.stl": 120}).index().group()
    assert model.name == "Big Behir" and "name" not in _pending(env, model)
    with pytest.raises(ActionError):
        actions.set_field(env.session, [model.id], "print_type", "laser")
    env.session.rollback()


def test_merge_moves_files(env):
    env.add({
        "Behir/Supported/Behir_Body_Supported.stl": 100,
        "Behir Extras/Behir_Head_Supported.stl": 120,
        "Behir Extras/Behir_Tail_Unsupported.stl": 130,
    }).index().group()
    target, source = _model(env, "Behir"), _model(env, "Behir Extras")
    files = {vf.file_id for vf in env.vfiles(target)} | {vf.file_id for vf in env.vfiles(source)}
    actions.merge(env.session, [source.id], target.id)
    env.session.commit()
    assert {vf.file_id for vf in env.vfiles(target)} == files
    assert sorted(v.support for v in env.variants(target)) == ["presupported", "unsupported"]
    assert env.vfiles(source) == [] and env.variants(source) == []
    assert source.status == "ignored" and f"Merged into model {target.id}" in source.notes
    assert _pending(env, source) == {}


def test_split_creates_model(env):
    env.add({
        "Ogre/Supported/Ogre_Body_Supported.stl": 100,
        "Ogre/Supported/Ogre_Club_Supported.stl": 110,
        "Ogre/Unsupported/Ogre_Body_Unsupported.stl": 120,
    }).index().group()
    model = _model(env, "Ogre")
    unsup = next(v for v in env.variants(model) if v.support == "unsupported")
    club = next(vf for vf in env.vfiles(model) if "Club" in _path(env, vf))
    _, new_id = actions.split(env.session, model.id, variant_ids=[unsup.id], file_ids=[club.file_id])
    env.session.commit()
    new = env.session.get(Model, new_id)
    assert new.status == "candidate"
    assert {vf.file_id for vf in env.vfiles(new)} == {club.file_id, *(vf.file_id for vf in env.vfiles(new)
                                                                       if vf.variant_id == unsup.id)}
    assert sorted(v.support for v in env.variants(new)) == ["presupported", "unsupported"]
    assert [_path(env, vf) for vf in env.vfiles(model)] == ["Ogre/Supported/Ogre_Body_Supported.stl"]
    assert "name" in _pending(env, new)
    with pytest.raises(ActionError):  # must leave something behind
        actions.split(env.session, model.id, file_ids=[vf.file_id for vf in env.vfiles(model)])
    env.session.rollback()


def test_ignore(env):
    env.add({"Promo/Promo_Banner.stl": 100}).index().group()
    model = _model(env, "Promo")
    actions.ignore(env.session, [model.id])
    env.session.commit()
    assert model.status == "ignored"
    env.add({"Promo/Promo_Banner_2.stl": 120}).index().group()  # stays out of the inbox
    assert len(env.vfiles(model)) == 1


def test_undo_merge_restores_exactly(env):
    env.add({
        "Behir/Supported/Behir_Body_Supported.stl": 100,
        "Behir Extras/Behir_Head_Supported.stl": 120,
        "Behir Extras/Behir_Tail_Unsupported.stl": 130,
    }).index().group()
    target, source = _model(env, "Behir"), _model(env, "Behir Extras")
    before = _dump(env)
    batch = actions.merge(env.session, [source.id], target.id)
    env.session.commit()
    assert _dump(env) != before
    assert actions.undo_last(env.session) == batch
    env.session.commit()
    assert _dump(env) == before
    assert env.session.get(InboxBatch, batch).undone_at is not None
    assert actions.undo_last(env.session) is None  # nothing else to undo


def test_undo_split_restores_exactly(env):
    env.add({
        "Ogre/Supported/Ogre_Body_Supported.stl": 100,
        "Ogre/Supported/Ogre_Club_Supported.stl": 110,
        "Ogre/Unsupported/Ogre_Body_Unsupported.stl": 120,
    }).index().group()
    model = _model(env, "Ogre")
    unsup = next(v for v in env.variants(model) if v.support == "unsupported")
    club = next(vf for vf in env.vfiles(model) if "Club" in _path(env, vf))
    before = _dump(env)
    batch, new_id = actions.split(env.session, model.id, variant_ids=[unsup.id], file_ids=[club.file_id])
    env.session.commit()
    assert actions.undo_last(env.session) == batch
    env.session.commit()
    assert _dump(env) == before
    assert env.session.get(Model, new_id) is None


def test_undo_walks_back_one_batch_at_a_time(env):
    env.add({"Behir/Behir_Body.stl": 100, "Ogre/Ogre.stl": 120}).index().group()
    behir, ogre = _model(env, "Behir"), _model(env, "Ogre")
    start = _dump(env)
    actions.set_field(env.session, [behir.id], "creator", "Synthetic Sculpts")
    env.session.commit()
    after_first = _dump(env)
    actions.accept(env.session, [behir.id, ogre.id])
    env.session.commit()
    actions.undo_last(env.session)
    env.session.commit()
    assert _dump(env) == after_first
    actions.undo_last(env.session)
    env.session.commit()
    assert _dump(env) == start
    assert env.session.scalar(select(func.count()).select_from(Creator)) == 0  # the created creator is gone


def _release_layout(env):
    env.add({
        "2021-01 - Alpha/Loot/Behir.stl": 100,
        "2021-02 - Beta/Loot/Ogre.stl": 110,
        "2021-03 - Gamma/Loot/Goblin.stl": 120,
    }).index().group()
    models = env.session.scalars(select(Model).order_by(Model.scope_key)).all()
    assert [m.name for m in models] == ["Loot", "Loot", "Loot"]
    return models


def test_learn_noise_regroups_pending_only(env):
    alpha, beta, gamma = _release_layout(env)
    actions.accept(env.session, [alpha.id])
    actions.set_field(env.session, [beta.id], "name", "Beta Loot")
    env.session.commit()
    accepted_before = (alpha.name, alpha.scope_key, sorted(
        (s.id, s.status, s.value) for s in env.session.scalars(select(Suggestion).where(Suggestion.model_id == alpha.id))
    ))
    result = actions.learn_segment(env.session, "Loot", "bucket")
    env.session.commit()
    rule = env.session.get(Rule, result.rule_id)
    assert (rule.kind, rule.origin, rule.payload["role"], rule.payload["value"]) == (
        "noise_token", "correction", "bucket", "loot")
    assert result.affected == 2
    assert (gamma.name, gamma.scope_key) == ("Goblin", "imp|gamma|goblin")
    assert (beta.name, beta.scope_key) == ("Beta Loot", "imp|beta|ogre")  # pinned name kept
    assert "name" not in _pending(env, beta)
    assert (alpha.name, alpha.scope_key, sorted(
        (s.id, s.status, s.value) for s in env.session.scalars(select(Suggestion).where(Suggestion.model_id == alpha.id))
    )) == accepted_before
    # undo removes the rule and restores the re-suggested candidates
    actions.undo_last(env.session)
    env.session.commit()
    assert env.session.get(Rule, result.rule_id) is None
    assert (gamma.name, gamma.scope_key) == ("Loot", "imp|gamma|loot")


def test_learn_alias_resuggests_pending_only(env):
    env.add({
        "Grimforge/Behir/Behir.stl": 100,
        "Grimforge/Ogre/Ogre.stl": 110,
        "Grimforge/Goblin/Goblin.stl": 120,
    }).index().group()
    behir, ogre, goblin = _model(env, "Behir"), _model(env, "Ogre"), _model(env, "Goblin")
    assert "creator" not in _pending(env, behir)
    actions.accept(env.session, [ogre.id])
    actions.set_field(env.session, [goblin.id], "creator", "Someone Else")
    env.session.commit()
    ogre_rows = sorted((s.id, s.status) for s in env.session.scalars(select(Suggestion).where(Suggestion.model_id == ogre.id)))
    result = actions.learn_alias(env.session, "Grimforge", "Grimforge Studio")
    env.session.commit()
    assert result.affected == 1
    creator = _pending(env, behir)["creator"]
    assert creator.value == "Grimforge Studio" and creator.rule_id == result.rule_id
    alias = env.session.scalars(select(CreatorAlias)).one()
    assert (alias.pattern, alias.source) == ("grimforge", "correction")
    assert env.session.get(Creator, alias.creator_id).name == "Grimforge Studio"
    assert "creator" not in _pending(env, goblin)
    assert env.session.get(Creator, goblin.creator_id).name == "Someone Else"
    assert sorted((s.id, s.status) for s in env.session.scalars(select(Suggestion).where(Suggestion.model_id == ogre.id))) == ogre_rows
    actions.undo_last(env.session)
    env.session.commit()
    assert env.session.scalars(select(CreatorAlias)).all() == []
    assert env.session.get(Rule, result.rule_id) is None
    assert "creator" not in _pending(env, behir)


def test_preview_counts_without_saving(env):
    env.add({"Grimforge/Behir/Behir.stl": 100, "Grimforge/Ogre/Ogre.stl": 110, "Other/Imp/Imp.stl": 90}).index().group()
    before = _dump(env)
    counts = [env.session.scalar(select(func.count()).select_from(t)) for t in (Rule, CreatorAlias, Creator, InboxBatch)]
    assert actions.preview_rule(env.session, "alias", {"segment_key": "Grimforge", "creator": "Grimforge Studio"}) == 2
    assert actions.preview_rule(env.session, "noise", {"segment_key": "Imp"}) == 1
    assert _dump(env) == before
    assert [env.session.scalar(select(func.count()).select_from(t)) for t in (Rule, CreatorAlias, Creator, InboxBatch)] == counts


def test_accept_add_files(env):
    env.add({"Behir/Supported/Behir_Body_Supported.stl": 100}).index().group()
    model = _model(env, "Behir")
    actions.accept(env.session, [model.id])
    env.session.commit()
    env.add({"Behir/Supported/Behir_Head_Supported.stl": 120, "Behir/Unsupported/Behir_Body.stl": 130}).index().group()
    add = env.suggestion(model, "add_files")
    actions.accept_add_files(env.session, add.id)
    env.session.commit()
    assert {vf.file_id for vf in env.vfiles(model)} >= set(add.value["file_ids"])
    assert len(env.vfiles(model)) == 3
    by_variant = {(v.support, v.scale_mm, v.edition): {vf.file_id for vf in env.vfiles(model) if vf.variant_id == v.id}
                  for v in env.variants(model)}
    for entry in add.value["variants"]:
        key = (entry["support"], entry["scale_mm"], entry["edition"])
        assert {f["file_id"] for f in entry["files"]} <= by_variant[key]
    assert add.status == "accepted"
    with pytest.raises(ActionError):
        actions.accept_add_files(env.session, add.id)


def test_stats_accept_and_fix_rates(env):
    names = ["Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf"]
    env.add({f"{n}/{n}.stl": 100 + i for i, n in enumerate(names)}).index().group()
    a, b, c, d, e, f, g = (_model(env, n) for n in names)
    actions.accept(env.session, [a.id, b.id, c.id])
    actions.set_field(env.session, [d.id], "name", "Delta Prime")
    actions.accept(env.session, [d.id])
    actions.merge(env.session, [e.id], f.id)
    actions.ignore(env.session, [g.id])
    env.session.commit()
    s = inbox_stats(env.session)
    assert s.candidates == 7
    assert (s.accepted_as_is, s.accepted_fixed, s.merged, s.split, s.ignored, s.pending) == (3, 1, 1, 0, 1, 1)
    assert s.fixed_by_field == {"name": 1}
    assert s.accept_rate == 0.75 and s.fix_rate == 0.25
    assert s.files_in_accepted == 4
    assert inbox_stats(env.session, scope="other").candidates == 0
    # an undone action no longer counts
    actions.undo_last(env.session)  # the ignore
    env.session.commit()
    assert inbox_stats(env.session).ignored == 0


# --- review fixes: isolation, alias precedence, merge routing, edge cases -------------------------


def _second_session(env):
    from haversack.db.engine import session_factory

    return session_factory(env.engine)()


def test_action_sees_other_sessions_committed_state(env):
    env.add({"Behir/Behir_Body.stl": 100}).index().group()
    model = _model(env, "Behir")
    other = _second_session(env)
    try:
        cached = other.get(Model, model.id)  # held, so `other` keeps it in its identity map
        assert cached.status == "candidate"
        actions.accept(env.session, [model.id])
        env.session.commit()
        with pytest.raises(ActionError):  # must validate against the committed state, not its cache
            actions.ignore(other, [model.id])
        other.rollback()
    finally:
        other.close()
    env.session.expire_all()
    assert env.session.get(Model, model.id).status == "accepted"


def test_action_holds_write_lock_from_validation_to_commit(env, monkeypatch):
    from conftest import try_concurrent_write

    env.add({"Behir/Behir_Body.stl": 100}).index().group()
    model = _model(env, "Behir")
    seen = []
    real = actions.dump_models

    def spy(*args, **kwargs):
        seen.append(try_concurrent_write(env.cfg.db_path))
        return real(*args, **kwargs)

    monkeypatch.setattr(actions, "dump_models", spy)
    actions.ignore(env.session, [model.id])
    env.session.commit()
    assert seen and all(e is not None and "locked" in e for e in seen)


def test_undo_holds_write_lock(env, monkeypatch):
    from conftest import try_concurrent_write

    env.add({"Behir/Behir_Body.stl": 100}).index().group()
    actions.ignore(env.session, [_model(env, "Behir").id])
    env.session.commit()
    seen = []
    real = actions._restore

    def spy(*args, **kwargs):
        seen.append(try_concurrent_write(env.cfg.db_path))
        return real(*args, **kwargs)

    monkeypatch.setattr(actions, "_restore", spy)
    actions.undo_last(env.session)
    env.session.commit()
    assert seen and "locked" in (seen[0] or "")


def test_learn_noise_path(env):
    alpha, beta, gamma = _release_layout(env)
    result = actions.learn_segment(env.session, "Loot", "noise")
    env.session.commit()
    assert env.session.get(Rule, result.rule_id).payload["role"] == "noise"
    assert result.affected == 3
    assert {m.name for m in (alpha, beta, gamma)} == {"Behir", "Ogre", "Goblin"}


def test_learn_twice_reuses_rule(env):
    _release_layout(env)
    first = actions.learn_segment(env.session, "Loot", "bucket")
    env.session.commit()
    rules = env.session.scalar(select(func.count()).select_from(Rule))
    again = actions.learn_segment(env.session, "loot", "bucket")
    env.session.commit()
    assert again.rule_id == first.rule_id and again.affected == 0
    assert env.session.scalar(select(func.count()).select_from(Rule)) == rules
    a1 = actions.learn_alias(env.session, "Alpha", "Alpha Studio")
    a2 = actions.learn_alias(env.session, "Alpha", "Alpha Studio")
    env.session.commit()
    assert a1.rule_id == a2.rule_id
    assert env.session.scalar(select(func.count()).select_from(CreatorAlias)) == 1


def test_learn_alias_overrides_seed_alias(env):
    env.session.add(Rule(kind="creator_alias", origin="seed", payload={
        "name": "seed-grimforge", "pattern": "Grimforge", "pattern_type": "exact", "creator": "Old Grimforge"}))
    env.session.commit()
    env.add({"Grimforge/Behir/Behir.stl": 100, "Grimforge/Ogre/Ogre.stl": 110}).index().group()
    behir, ogre = _model(env, "Behir"), _model(env, "Ogre")
    assert _pending(env, behir)["creator"].value == "Old Grimforge"
    result = actions.learn_alias(env.session, "Grimforge", "Grimforge Studio")
    env.session.commit()
    assert result.affected == 2
    assert _pending(env, behir)["creator"].value == "Grimforge Studio"
    assert _pending(env, ogre)["creator"].rule_id == result.rule_id
    # a newer correction beats an older one
    actions.learn_alias(env.session, "Grimforge", "Grimforge Again")
    env.session.commit()
    assert _pending(env, behir)["creator"].value == "Grimforge Again"


def test_learn_change_only_in_a_suggestion_counts(env):
    env.add({"Grimforge/2021-01 - Loot/Behir/Behir.stl": 100}).index().group()
    behir = _model(env, "Behir")
    actions.set_field(env.session, [behir.id], "creator", "Grimforge Studio")
    env.session.commit()
    row = (behir.name, behir.confidence, behir.scope_key)
    assert "release" not in _pending(env, behir)
    assert actions.preview_rule(env.session, "alias", {"segment_key": "Grimforge", "creator": "Grimforge Studio"}) == 1
    result = actions.learn_alias(env.session, "Grimforge", "Grimforge Studio")
    env.session.commit()
    assert result.affected == 1
    assert (behir.name, behir.confidence, behir.scope_key) == row
    assert _pending(env, behir)["release"].value == {"title": "Loot", "date": "2021-01"}


def test_learn_reruns_only_candidates_with_the_segment(env, monkeypatch):
    env.add({"Loot/Behir/Behir.stl": 100, "Other/Ogre/Ogre.stl": 110}).index().group()
    behir = _model(env, "Behir")
    calls = []
    real = actions.suggest_for
    monkeypatch.setattr(actions, "suggest_for", lambda s, m, *a, **k: calls.append(m.id) or real(s, m, *a, **k))
    actions.learn_segment(env.session, "Loot", "noise")
    env.session.commit()
    assert calls == [behir.id]


def test_preview_is_read_only(env, monkeypatch):
    env.add({"Grimforge/Behir/Behir.stl": 100}).index().group()
    from sqlalchemy import event

    monkeypatch.setattr(actions, "_begin", lambda s: pytest.fail("preview took the write lock"), raising=False)
    writes = []

    def spy(conn, cursor, statement, *args):
        if statement.lstrip().split()[0].upper() in ("INSERT", "UPDATE", "DELETE", "BEGIN", "SAVEPOINT"):
            writes.append(statement)

    event.listen(env.engine, "before_cursor_execute", spy)
    try:
        assert actions.preview_rule(env.session, "alias", {"segment_key": "Grimforge", "creator": "G"}) == 1
    finally:
        event.remove(env.engine, "before_cursor_execute", spy)
    assert writes == []
    assert not env.session.new and not env.session.dirty


def test_accept_skips_pending_suggestion_of_pinned_field(env):
    env.add({"Behir/Behir_Body.stl": 100}).index().group()
    model = _model(env, "Behir")
    actions.set_field(env.session, [model.id], "name", "Owner Name")
    env.session.add(Suggestion(model_id=model.id, field="name", value="Rule Name", confidence=0.8, status="pending"))
    env.session.commit()
    actions.accept(env.session, [model.id])
    env.session.commit()
    assert model.name == "Owner Name"
    stray = env.session.scalars(select(Suggestion).where(Suggestion.explanation.is_(None),
                                                         Suggestion.field == "name")).one()
    assert stray.status == "pending"


def test_merge_into_accepted_target(env):
    env.add({"Behir/Supported/Behir_Body_Supported.stl": 100, "Behir Extras/Behir_Head.stl": 120}).index().group()
    target, source = _model(env, "Behir"), _model(env, "Behir Extras")
    actions.accept(env.session, [target.id])
    env.session.commit()
    actions.merge(env.session, [source.id], target.id)
    env.session.commit()
    assert target.status == "accepted" and len(env.vfiles(target)) == 2
    assert _pending(env, target) == {}
    assert source.status == "ignored"


def test_group_routes_merged_source_files_to_candidate_target(env):
    env.add({"Behir/Behir_Body.stl": 100, "Behir Extras/Behir_Head.stl": 120}).index().group()
    target, source = _model(env, "Behir"), _model(env, "Behir Extras")
    actions.merge(env.session, [source.id], target.id)
    env.session.commit()
    env.add({"Behir Extras/Behir_Tail.stl": 130}).index()
    stats = env.group()
    assert stats.candidates_new == 0
    assert len(env.vfiles(target)) == 3 and env.vfiles(source) == []


def test_group_routes_merged_source_files_to_accepted_target(env):
    env.add({"Behir/Behir_Body.stl": 100, "Behir Extras/Behir_Head.stl": 120}).index().group()
    target, source = _model(env, "Behir"), _model(env, "Behir Extras")
    actions.merge(env.session, [source.id], target.id)
    actions.accept(env.session, [target.id])
    env.session.commit()
    env.add({"Behir Extras/Behir_Tail.stl": 130, "Behir/Behir_Wing.stl": 140}).index()
    stats = env.group()
    assert stats.candidates_new == 0
    add = env.suggestion(target, "add_files")
    assert len(add.value["file_ids"]) == 2  # both keys' new files in one suggestion
    assert len(env.vfiles(target)) == 2


def test_split_refuses_moving_nothing(env):
    env.add({"Ogre/Ogre_Body.stl": 100, "Ogre/Ogre_Head.stl": 110}).index().group()
    model = _model(env, "Ogre")
    empty = Variant(model_id=model.id, support="presupported", scale_mm=None, edition=None)
    env.session.add(empty)
    env.session.commit()
    with pytest.raises(ActionError) as exc:
        actions.split(env.session, model.id, variant_ids=[empty.id])
    assert exc.value.status == 422
    env.session.rollback()


def test_split_keeps_edition_as_is(env):
    env.add({"Ogre/Ogre_Body.stl": 100, "Ogre/Ogre_Head.stl": 110}).index().group()
    model = _model(env, "Ogre")
    (variant,) = env.variants(model)
    variant.edition = None
    env.session.commit()
    head = next(vf for vf in env.vfiles(model) if "Head" in _path(env, vf))
    _, new_id = actions.split(env.session, model.id, file_ids=[head.file_id])
    env.session.commit()
    (new_variant,) = env.variants(env.session.get(Model, new_id))
    assert new_variant.edition is None


def test_stats_with_split_and_add_files(env):
    env.add({"Ogre/Ogre_Body.stl": 100, "Ogre/Ogre_Head.stl": 110, "Imp/Imp.stl": 90}).index().group()
    ogre, imp = _model(env, "Ogre"), _model(env, "Imp")
    head = next(vf for vf in env.vfiles(ogre) if "Head" in _path(env, vf))
    _, new_id = actions.split(env.session, ogre.id, file_ids=[head.file_id])
    actions.accept(env.session, [ogre.id, new_id, imp.id])
    env.session.commit()
    env.add({"Imp/Imp_Tail.stl": 95}).index().group()
    actions.accept_add_files(env.session, env.suggestion(imp, "add_files").id)
    env.session.commit()
    s = inbox_stats(env.session)
    assert (s.candidates, s.split, s.accepted_as_is, s.accepted_fixed) == (3, 1, 1, 2)
    assert s.fixed_by_field == {"split": 2}
    assert s.files_in_accepted == 4
    assert s.accept_rate == pytest.approx(1 / 3, abs=1e-4)


def test_reject_add_files_undo_and_not_resurrected(env):
    env.add({"Behir/Supported/Behir_Body_Supported.stl": 100}).index().group()
    model = _model(env, "Behir")
    actions.accept(env.session, [model.id])
    env.session.commit()
    env.add({"Behir/Supported/Behir_Head_Supported.stl": 120}).index().group()
    add = env.suggestion(model, "add_files")
    before = _dump(env)
    batch_id = actions.reject_add_files(env.session, add.id)
    env.session.commit()
    env.session.refresh(add)
    assert add.status == "rejected" and len(env.vfiles(model)) == 1
    (c,) = env.session.scalars(select(Correction).where(Correction.batch_id == batch_id)).all()
    assert (c.action, c.model_id, c.field, c.suggestion_id) == ("reject_add_files", model.id, "add_files", add.id)
    with pytest.raises(ActionError):
        actions.reject_add_files(env.session, add.id)
    env.session.rollback()
    # undo brings the pending suggestion back exactly
    assert actions.undo_last(env.session) == batch_id
    env.session.commit()
    assert _dump(env) == before
    # dismissed again, a regroup does not suggest the same file set again
    actions.reject_add_files(env.session, add.id)
    env.session.commit()
    env.group()
    env.session.expire_all()
    assert env.session.scalars(select(Suggestion).where(
        Suggestion.field == "add_files", Suggestion.status == "pending")).all() == []


def test_reject_add_files_unknown_suggestion(env):
    with pytest.raises(ActionError):
        actions.reject_add_files(env.session, 12345)


def test_set_support_relabels_variant(env):
    env.add({
        "Meld/Presupport/Meld_Body_Supported.stl": 100,
        "Meld/Meld_Body.stl": 110,
        "Meld/Meld_Leg.stl": 120,
    }).index().group()
    model = _model(env, "Meld")
    unknown = next(v for v in env.variants(model) if v.support == "unknown")
    before = _dump(env)
    actions.set_support(env.session, model.id, unknown.id, "unsupported")
    env.session.commit()
    assert sorted(v.support for v in env.variants(model)) == ["presupported", "unsupported"]
    assert len(env.vfiles(model)) == 3
    assert _commit(env, actions.undo_last(env.session)) is not None
    assert _dump(env) == before


def test_set_support_joins_existing_variant(env):
    env.add({  # Leg is no twin of Body: it stays unknown
        "Meld/Presupport/Meld_Body_Supported.stl": 100,
        "Meld/Meld_Leg.stl": 110,
    }).index().group()
    model = _model(env, "Meld")
    unknown = next(v for v in env.variants(model) if v.support == "unknown")
    actions.set_support(env.session, model.id, unknown.id, "presupported")
    env.session.commit()
    assert [v.support for v in env.variants(model)] == ["presupported"]
    assert len(env.vfiles(model)) == 2


def test_set_support_counts_as_fix_and_validates(env):
    env.add({"Meld/Meld_Body.stl": 110}).index().group()
    model = _model(env, "Meld")
    (variant,) = env.variants(model)
    with pytest.raises(ActionError):
        actions.set_support(env.session, model.id, variant.id, "sideways")
    env.session.rollback()
    with pytest.raises(ActionError):
        actions.set_support(env.session, model.id, variant.id + 999, "unsupported")
    env.session.rollback()
    actions.set_support(env.session, model.id, variant.id, "unsupported")
    env.session.commit()
    actions.accept(env.session, [model.id])
    env.session.commit()
    s = inbox_stats(env.session)
    assert s.accepted_fixed == 1 and s.fixed_by_field == {"support": 1}


def test_set_file_support_moves_only_ticked_files(env):
    env.add({
        "Meld/Meld_Body.stl": 100,
        "Meld/Meld_Head.stl": 110,
        "Meld/Meld_Leg.stl": 120,
    }).index().group()
    model = _model(env, "Meld")
    (unknown,) = env.variants(model)
    head, leg = [vf for vf in env.vfiles(model) if "Body" not in _path(env, vf)]
    before = _dump(env)
    actions.set_file_support(env.session, model.id, [head.file_id, leg.file_id], "presupported")
    env.session.commit()
    by_support = {v.support: v for v in env.variants(model)}
    assert set(by_support) == {"unknown", "presupported"}
    moved = {vf.file_id for vf in env.vfiles(model) if vf.variant_id == by_support["presupported"].id}
    assert moved == {head.file_id, leg.file_id}
    assert _commit(env, actions.undo_last(env.session)) is not None
    assert _dump(env) == before


def test_set_file_support_all_files_empties_old_variant(env):
    env.add({  # Leg is no twin of Body: it stays unknown
        "Meld/Presupport/Meld_Body_Supported.stl": 100,
        "Meld/Meld_Leg.stl": 110,
    }).index().group()
    model = _model(env, "Meld")
    unknown = next(v for v in env.variants(model) if v.support == "unknown")
    ids = [vf.file_id for vf in env.vfiles(model) if vf.variant_id == unknown.id]
    actions.set_file_support(env.session, model.id, ids, "presupported")
    env.session.commit()
    assert [v.support for v in env.variants(model)] == ["presupported"]
    assert len(env.vfiles(model)) == 2


def test_set_file_support_validates(env):
    env.add({"Meld/Meld_Body.stl": 110}).index().group()
    model = _model(env, "Meld")
    (vf,) = env.vfiles(model)
    for files, support in (([], "unsupported"), ([vf.file_id + 999], "unsupported"), ([vf.file_id], "nope")):
        with pytest.raises(ActionError):
            actions.set_file_support(env.session, model.id, files, support)
        env.session.rollback()
    actions.set_file_support(env.session, model.id, [vf.file_id], "unsupported")
    env.session.commit()
    actions.accept(env.session, [model.id])
    env.session.commit()
    assert inbox_stats(env.session).fixed_by_field == {"support": 1}


def _segment_kind(env, model, raw):
    from haversack.intake.analyze import Analyzer
    from haversack.intake.rules import active_rules
    analyzer = Analyzer(active_rules(env.session), lambda i: env.session.get(Location, i))
    vf = env.session.scalars(
        select(VariantFile).join(Variant, Variant.id == VariantFile.variant_id).where(Variant.model_id == model.id)
    ).first()
    loc = env.session.get(Location, vf.location_id)
    return {s.raw: s.cls.kind for s in analyzer.chain(loc)[0]}[raw]


def test_noise_overrides_an_earlier_alias_for_the_same_segment(env):
    env.add({"Grimforge/Behir/Behir.stl": 100, "Grimforge/Ogre/Ogre.stl": 110}).index().group()
    behir = _model(env, "Behir")
    alias = actions.learn_alias(env.session, "Grimforge", "Grimforge Studio")
    env.session.commit()
    assert _pending(env, behir)["creator"].value == "Grimforge Studio"
    result = actions.learn_segment(env.session, "Grimforge", "noise")
    env.session.commit()
    assert env.session.get(Rule, alias.rule_id).enabled is False
    assert env.session.scalars(select(CreatorAlias)).all() == []
    assert "creator" not in _pending(env, behir)
    assert _segment_kind(env, behir, "Grimforge") == "noise"
    assert result.affected == 2
    # undo brings the alias back
    actions.undo_last(env.session)
    env.session.commit()
    assert env.session.get(Rule, alias.rule_id).enabled is True
    assert env.session.scalars(select(CreatorAlias)).one().pattern == "grimforge"
    assert _pending(env, behir)["creator"].value == "Grimforge Studio"


def test_reusing_a_noise_rule_still_overrides_a_newer_alias(env):
    """The NAS case: noise was learned after the alias but the alias kept winning; learning it
    again must switch the alias off even though the noise rule already exists."""
    env.add({"Grimforge/Behir/Behir.stl": 100}).index().group()
    behir = _model(env, "Behir")
    alias = actions.learn_alias(env.session, "Grimforge", "Grimforge Studio")
    env.session.add(Rule(kind="noise_token", origin="correction", enabled=True, payload={
        "name": "correction-noise-grimforge", "match": "literal", "value": "grimforge", "role": "noise"}))
    env.session.commit()
    assert _segment_kind(env, behir, "Grimforge") == "creator"
    actions.learn_segment(env.session, "Grimforge", "noise")
    env.session.commit()
    assert env.session.get(Rule, alias.rule_id).enabled is False
    assert _segment_kind(env, behir, "Grimforge") == "noise"


def test_alias_overrides_an_earlier_noise_rule_for_the_same_segment(env):
    env.add({"Grimforge/Behir/Behir.stl": 100}).index().group()
    behir = _model(env, "Behir")
    noise = actions.learn_segment(env.session, "Grimforge", "noise")
    env.session.commit()
    actions.learn_alias(env.session, "Grimforge", "Grimforge Studio")
    env.session.commit()
    assert env.session.get(Rule, noise.rule_id).enabled is False
    assert _segment_kind(env, behir, "Grimforge") == "creator"
    actions.undo_last(env.session)
    env.session.commit()
    assert env.session.get(Rule, noise.rule_id).enabled is True


def test_bucket_overrides_an_earlier_noise_rule_for_the_same_segment(env):
    _release_layout(env)
    noise = actions.learn_segment(env.session, "Loot", "noise")
    env.session.commit()
    bucket = actions.learn_segment(env.session, "Loot", "bucket")
    env.session.commit()
    assert env.session.get(Rule, noise.rule_id).enabled is False
    assert env.session.get(Rule, bucket.rule_id).enabled is True


def test_owner_support_edit_clears_recorded_source(env):
    env.add({
        "Meld/Presupport/Meld_Body_Supported.stl": 100,
        "Meld/Meld_Body.stl": 110,
    }).index().group()
    model = _model(env, "Meld")
    body = next(vf for vf in env.vfiles(model) if _path(env, vf) == "Meld/Meld_Body.stl")
    assert body.support_rule_id is not None and body.support_twin_id is not None  # inferred from its twin
    actions.set_file_support(env.session, model.id, [body.file_id], "unknown")
    env.session.commit()
    env.session.expire_all()
    body = env.session.get(VariantFile, body.id)
    assert env.session.get(Variant, body.variant_id).support == "unknown"
    assert body.support_rule_id is None and body.support_twin_id is None
    assert _commit(env, actions.undo_last(env.session)) is not None
    env.session.expire_all()
    body = env.session.get(VariantFile, body.id)
    assert body.support_rule_id is not None and body.support_twin_id is not None  # undo restores them
    actions.set_support(env.session, model.id, body.variant_id, "unknown")
    env.session.commit()
    env.session.expire_all()
    body = env.session.get(VariantFile, body.id)
    assert env.session.get(Variant, body.variant_id).support == "unknown"
    assert body.support_rule_id is None and body.support_twin_id is None


def _categories(env, model):
    env.session.expire_all()
    return sorted(env.session.scalars(select(ModelCategory.category_id).where(ModelCategory.model_id == model.id)))


def test_set_category_and_undo(env):
    env.add({"Behir/Behir_Body.stl": 100, "Ogre/Ogre_Body.stl": 110}).index().group()
    behir, ogre = _model(env, "Behir"), _model(env, "Ogre")
    monsters = Category(name="Monsters")
    env.session.add(monsters)
    env.session.flush()
    dragons = Category(name="Dragons", parent_id=monsters.id)
    env.session.add(dragons)
    env.session.commit()

    batch = _commit(env, actions.set_field(env.session, [behir.id], "category", [dragons.id, monsters.id]))
    assert _categories(env, behir) == sorted([monsters.id, dragons.id])
    assert "category" in env.session.get(Model, behir.id).pinned_fields
    (fix,) = env.session.scalars(select(Correction).where(Correction.batch_id == batch)).all()
    assert (fix.field, fix.before, fix.after) == ("category", [], sorted([monsters.id, dragons.id]))
    _commit(env, actions.set_field(env.session, [behir.id], "category", [dragons.id]))  # replaces, not adds
    assert _categories(env, behir) == [dragons.id]
    with pytest.raises(ActionError):
        actions.set_field(env.session, [behir.id], "category", [999999])
    env.session.rollback()
    with pytest.raises(ActionError):
        actions.set_field(env.session, [behir.id], "category", "Dragons")
    env.session.rollback()
    _commit(env, actions.undo_last(env.session))
    assert _categories(env, behir) == sorted([monsters.id, dragons.id])
    _commit(env, actions.undo_last(env.session))
    assert _categories(env, behir) == []

    # accepting a candidate with a pending category suggestion links it
    rule_id = env.session.scalars(select(Rule.id).where(Rule.kind == "normalize")).first()
    env.session.add(Suggestion(model_id=ogre.id, field="category", value=[monsters.id], confidence=0.8,
                               rule_id=rule_id, explanation="Category from the curated folder tree", status="pending"))
    env.session.commit()
    _commit(env, actions.accept(env.session, [ogre.id]))
    assert _categories(env, ogre) == [monsters.id]
    stats = inbox_stats(env.session)
    assert stats.accepted_as_is == 1
    _commit(env, actions.undo_last(env.session))
    assert _categories(env, ogre) == [] and env.session.get(Model, ogre.id).status == "candidate"

    # a snapshot from before categories (no model_category table) leaves them alone on undo
    _commit(env, actions.set_field(env.session, [ogre.id], "category", [dragons.id]))
    batch = env.session.get(InboxBatch, _commit(env, actions.ignore(env.session, [ogre.id])))
    snap = dict(batch.snapshot)
    snap["tables"] = [t for t in snap["tables"] if t != "model_category"]
    snap["rows"] = {k: v for k, v in snap["rows"].items() if k != "model_category"}
    batch.snapshot = snap
    env.session.commit()
    env.session.execute(ModelCategory.__table__.delete().where(ModelCategory.model_id == ogre.id))
    env.session.add(ModelCategory(model_id=ogre.id, category_id=monsters.id))
    env.session.commit()
    _commit(env, actions.undo_last(env.session))
    assert env.session.get(Model, ogre.id).status == "candidate"
    assert _categories(env, ogre) == [monsters.id]


def test_accept_skips_category_suggestion_all_withdrawn(env):
    env.add({"Behir/Behir_Body.stl": 100}).index().group()
    model = _model(env, "Behir")
    kept, gone = Category(name="Monsters"), Category(name="Gone")
    env.session.add_all([kept, gone])
    env.session.flush()
    env.session.add(ModelCategory(model_id=model.id, category_id=kept.id))
    rule_id = env.session.scalars(select(Rule.id).where(Rule.kind == "normalize")).first()
    s = Suggestion(model_id=model.id, field="category", value=[gone.id], confidence=0.8, rule_id=rule_id,
                   explanation="Category from the curated folder tree", status="pending")
    env.session.add(s)
    env.session.flush()
    env.session.delete(gone)
    env.session.commit()
    batch = _commit(env, actions.accept(env.session, [model.id]))
    assert _categories(env, model) == [kept.id]
    assert env.session.get(Suggestion, s.id).status == "superseded"
    fields = {c.field for c in env.session.scalars(select(Correction).where(Correction.batch_id == batch))}
    assert "category" not in fields
