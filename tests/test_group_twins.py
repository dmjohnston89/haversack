"""Grouping infers an unmarked file's support state from a labelled twin and records why."""

import pytest
from sqlalchemy import select

from haversack.db.models import Location, Model, Rule, Suggestion, Variant, VariantFile
from haversack.intake import actions
from test_intake_group import Env


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.session.close()
    e.engine.dispose()


def _loc(env, path):
    return env.session.scalars(select(Location).where(Location.rel_path == path)).one()


def _vf(env, path):
    loc = _loc(env, path)
    return env.session.scalars(select(VariantFile).where(VariantFile.file_id == loc.file_id)).one()


def _support(env, path):
    return env.session.get(Variant, _vf(env, path).variant_id).support


def _rule_id(env, name):
    return env.session.scalars(
        select(Rule.id).where(Rule.kind == "normalize", Rule.origin == "builtin")
        .where(Rule.payload["name"].as_string() == name)
    ).one()


SUPPORTED = "Behir/Supported/Behir_Body_Supported.stl"
UNMARKED = "Behir/Behir_Body.stl"


def test_unmarked_twin_lands_in_unsupported_variant(env):
    env.add({SUPPORTED: 100, UNMARKED: 110}).index().group()
    (model,) = env.models()
    assert sorted(v.support for v in env.variants(model)) == ["presupported", "unsupported"]
    assert _support(env, UNMARKED) == "unsupported"
    vf = _vf(env, UNMARKED)
    assert vf.support_rule_id == _rule_id(env, "support-twin")
    assert vf.support_twin_id == _loc(env, SUPPORTED).file_id
    src = _vf(env, SUPPORTED)
    rule = env.session.get(Rule, src.support_rule_id)
    assert rule.kind == "variant_token" and src.support_twin_id is None


def test_mirror_twin_lands_in_presupported_variant(env):
    unsupported = "Behir/Unsupported/Behir_Body_Unsupported.stl"
    env.add({unsupported: 100, UNMARKED: 110}).index().group()
    (model,) = env.models()
    assert sorted(v.support for v in env.variants(model)) == ["presupported", "unsupported"]
    vf = _vf(env, UNMARKED)
    assert _support(env, UNMARKED) == "presupported"
    assert vf.support_rule_id == _rule_id(env, "support-twin-mirror")
    assert vf.support_twin_id == _loc(env, unsupported).file_id


def test_fdm_model_skips_inference_from_3mf(env):
    # No presupported file, so the 3MF makes the model fdm (a presupported one would make it resin).
    env.add({
        "Behir/Unsupported/Behir_Body_Unsupported.stl": 100,
        UNMARKED: 110,
        "Behir/Behir_Stand.3mf": 120,
    }).index().group()
    (model,) = env.models()
    assert _support(env, UNMARKED) == "unknown"
    vf = _vf(env, UNMARKED)
    assert vf.support_rule_id is None and vf.support_twin_id is None


def test_fdm_model_skips_inference_when_pinned(env):
    env.add({SUPPORTED: 100}).index().group()
    (model,) = env.models()
    model.print_type = "fdm"
    model.pinned_fields = ["print_type"]
    env.session.commit()
    env.add({UNMARKED: 110}).index().group()
    assert _support(env, UNMARKED) == "unknown"
    assert _vf(env, UNMARKED).support_rule_id is None


def test_pinned_non_fdm_print_type_still_infers(env):
    env.add({
        "Behir/Unsupported/Behir_Body_Unsupported.stl": 100,
        "Behir/Behir_Stand.3mf": 120,
    }).index().group()
    (model,) = env.models()
    model.print_type = "resin"
    model.pinned_fields = ["print_type"]
    env.session.commit()
    env.add({UNMARKED: 110}).index().group()
    assert _support(env, UNMARKED) == "presupported"


def test_existing_files_never_move_and_owner_label_counts(env):
    env.add({UNMARKED: 100}).index().group()
    (model,) = env.models()
    (variant,) = env.variants(model)
    assert variant.support == "unknown"
    actions.set_support(env.session, model.id, variant.id, "presupported")
    env.session.commit()
    later = "Behir/Behir_Body_v03.stl"
    env.add({later: 130}).index().group()
    assert env.models() == [model]
    assert _support(env, later) == "unsupported"
    vf = _vf(env, later)
    assert vf.support_rule_id == _rule_id(env, "support-twin")
    assert vf.support_twin_id == _loc(env, UNMARKED).file_id
    assert _support(env, UNMARKED) == "presupported"


def test_twin_labels_do_not_chain(env):
    env.add({UNMARKED: 100}).index().group()
    (model,) = env.models()
    (variant,) = env.variants(model)
    actions.set_support(env.session, model.id, variant.id, "presupported")
    env.session.commit()
    _vf(env, UNMARKED).support_rule_id = _rule_id(env, "support-twin")  # as if a twin had labelled it
    env.session.commit()
    later = "Behir/Behir_Body_v03.stl"
    env.add({later: 130}).index().group()
    assert _support(env, later) == "unknown"
    vf = _vf(env, later)
    assert vf.support_rule_id is None and vf.support_twin_id is None


def test_staged_arrival_matches_simultaneous_arrival(env):
    env.add({SUPPORTED: 100, UNMARKED: 110}).index().group()
    assert _support(env, UNMARKED) == "unsupported"
    twin_rule = _rule_id(env, "support-twin")
    before = (_vf(env, UNMARKED).variant_id, _vf(env, UNMARKED).support_rule_id)
    assert before[1] == twin_rule
    later = "Behir/Behir_Body_v2.stl"
    env.add({later: 130}).index().group()
    assert _support(env, later) == "unknown"  # two unmarked twins: ambiguous, as if both had arrived at once
    assert (_vf(env, UNMARKED).variant_id, _vf(env, UNMARKED).support_rule_id) == before


def test_accepted_model_add_files_carries_inference(env):
    env.add({SUPPORTED: 100}).index().group()
    (model,) = env.models()
    actions.accept(env.session, [model.id])
    env.session.commit()
    env.add({UNMARKED: 110}).index().group()
    new = _loc(env, UNMARKED)
    twin_rule = _rule_id(env, "support-twin")
    s = env.session.scalars(select(Suggestion).where(
        Suggestion.model_id == model.id, Suggestion.field == "add_files", Suggestion.status == "pending")).one()
    (entry,) = s.value["variants"]
    assert entry["support"] == "unsupported"
    (f,) = entry["files"]
    assert f["file_id"] == new.file_id
    assert f["support_rule_id"] == twin_rule
    assert f["support_twin_id"] == _loc(env, SUPPORTED).file_id
    env.group()  # unchanged on a rerun
    assert env.session.scalars(select(Suggestion).where(
        Suggestion.model_id == model.id, Suggestion.field == "add_files", Suggestion.status == "pending")).one().id == s.id
    actions.accept_add_files(env.session, s.id)
    env.session.commit()
    vf = _vf(env, UNMARKED)
    assert _support(env, UNMARKED) == "unsupported"
    assert (vf.support_rule_id, vf.support_twin_id) == (twin_rule, _loc(env, SUPPORTED).file_id)


def test_regroup_is_idempotent(env):
    env.add({SUPPORTED: 100, UNMARKED: 110}).index().group()

    def rows():
        env.session.expire_all()
        return sorted(
            (vf.id, vf.variant_id, vf.support_rule_id, vf.support_twin_id)
            for vf in env.session.scalars(select(VariantFile))
        )

    before = rows()
    stats = env.group()
    assert stats.files_grouped == 0
    assert rows() == before
    assert _rule_id(env, "support-twin") in {vf[2] for vf in before}
    assert len(env.session.scalars(select(Model)).all()) == 1
