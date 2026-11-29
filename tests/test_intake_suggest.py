"""Metadata suggestions for candidate models (spec 8.4)."""

import pytest
from sqlalchemy import func, select

from haversack.db.models import Creator, Model, Release, Rule, Suggestion
from haversack.intake.rules import active_rules
from haversack.intake.suggest import suggest_for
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


def test_name_from_segment_confidence(env):
    env.add({"Behir/Behir_Body.stl": 100}).index().group()
    name = _pending(env, _model(env, "Behir"))["name"]
    assert (name.value, name.confidence) == ("Behir", 0.8)


def test_underscored_folder_name_display(env):
    env.add({"Frost_Giant/FG_Body.stl": 100}).index().group()
    assert [m.name for m in env.session.scalars(select(Model))] == ["Frost Giant"]


def test_patreon_style_creator(env):
    env.add({
        "Acme Minis - March 2022/Goblin/Goblin.stl": 100,
        "Zed Patreon/Orc/Orc.stl": 120,
    }).index().group()
    goblin = _pending(env, _model(env, "Goblin"))["creator"]
    assert (goblin.value, goblin.confidence) == ("Acme Minis", 0.6)
    assert "Acme Minis - March 2022" in goblin.explanation
    orc = _pending(env, _model(env, "Orc"))["creator"]
    assert (orc.value, orc.confidence) == ("Zed", 0.6)
    assert _model(env, "Goblin").confidence == pytest.approx(0.6)


def test_no_creator_no_release_no_purchased(env):
    env.add({"2021-03 - Spring/Dryad/Dryad.stl": 100}).index().group()
    pending = _pending(env, _model(env, "Dryad"))
    assert "creator" not in pending and "release" not in pending and "purchased" not in pending


def _bestiarum(env, release_creator):
    creator = Creator(name=release_creator)
    env.session.add(creator)
    env.session.flush()
    env.session.add(Release(title="Skragoths", date_hint="2021-10", purchased=True, creator_id=creator.id))
    env.session.add(Rule(
        kind="creator_alias",
        payload={"name": "a", "pattern": "Bestiarum", "pattern_type": "prefix", "creator": "Bestiarum Miniatures"},
        origin="correction",
    ))
    env.session.commit()
    env.add({"Bestiarum/2021-10 - Skragoths/Warrior/Warrior.stl": 100}).index().group()
    return _pending(env, _model(env, "Warrior"))


def test_purchased_via_release(env):
    pending = _bestiarum(env, "Bestiarum Miniatures")
    assert pending["release"].value == {"title": "Skragoths", "date": "2021-10"}
    assert pending["release"].rule_id is not None
    assert pending["purchased"].value is True and pending["purchased"].rule_id is not None


def test_purchased_not_matched_across_creators(env):
    pending = _bestiarum(env, "Somebody Else")
    assert "release" in pending and "purchased" not in pending


def test_resin_from_sliced_file(env):
    env.add({"Wyvern/Wyvern.ctb": 100}).index().group()
    pt = _pending(env, _model(env, "Wyvern"))["print_type"]
    assert (pt.value, pt.confidence) == ("resin", 0.8)
    assert "sliced" in pt.explanation


def test_presupported_explanation_names_support_rule(env):
    env.add({"Behir/Supported/Behir_Supported.stl": 100}).index().group()
    pt = _pending(env, _model(env, "Behir"))["print_type"]
    assert pt.explanation.startswith("Print type resin: presupported files present")
    assert "variant_token/support-supported" in pt.explanation


def test_suggest_for_idempotent_and_supersedes_unpinned_only(env):
    env.add({"Behir/Behir_Body.stl": 100}).index().group()
    model = _model(env, "Behir")
    rules = active_rules(env.session)
    n = env.session.scalar(select(func.count()).select_from(Suggestion))
    suggest_for(env.session, model, rules)
    env.session.commit()
    assert env.session.scalar(select(func.count()).select_from(Suggestion)) == n  # identical -> kept

    old = _pending(env, model)
    old["name"].value = "Something else"  # pretend an older rule gave another answer
    model.pinned_fields = ["print_type"]
    env.session.commit()
    suggest_for(env.session, model, rules)
    env.session.commit()
    env.session.refresh(old["name"])
    assert old["name"].status == "superseded"
    assert _pending(env, model)["name"].value == "Behir"
    assert _pending(env, model)["print_type"].id == old["print_type"].id  # pinned: untouched


def test_suggest_for_skips_accepted(env):
    env.add({"Behir/Behir_Body.stl": 100}).index().group()
    model = _model(env, "Behir")
    model.status = "accepted"
    env.session.commit()
    before = env.session.scalar(select(func.count()).select_from(Suggestion))
    assert suggest_for(env.session, model, active_rules(env.session)) == []
    assert env.session.scalar(select(func.count()).select_from(Suggestion)) == before


def test_rejected_creator_does_not_count_toward_confidence(env):
    env.add({"Zed Patreon/Orc/Orc.stl": 100}).index().group()
    orc = _model(env, "Orc")
    assert orc.confidence == pytest.approx(0.6)
    _pending(env, orc)["creator"].status = "rejected"
    env.session.commit()
    suggest_for(env.session, orc, active_rules(env.session))
    env.session.commit()
    assert orc.confidence == pytest.approx(0.72)  # name 0.8 x 0.9, as if no creator


@pytest.mark.parametrize("path, hit", [
    ("Hylian Shield Kit No AMS No Glue/Shield.stl", "No AMS"),
    ("Sandworm_Print_in_Place/Sandworm.stl", "Print_in_Place"),
    ("Dice Tower/Tower_support-free.stl", "support-free"),
    ("Mount/FDM/Mount.stl", "FDM"),
])
def test_fdm_from_path_words(env, path, hit):
    env.add({path: 100}).index().group()
    (model,) = env.models()
    pt = _pending(env, model)["print_type"]
    assert (pt.value, pt.confidence) == ("fdm", 0.7)
    assert f'"{hit}"' in pt.explanation and "normalize/print-type-fdm" in pt.explanation


def test_fdm_from_3mf_and_gcode(env):
    env.add({"Stand/Stand.3mf": 100, "Clip/Clip.gcode": 100}).index().group()
    for name, ext in (("Stand", "3mf"), ("Clip", "gcode")):
        pt = _pending(env, _model(env, name))["print_type"]
        assert pt.value == "fdm" and f".{ext}" in pt.explanation


def test_resin_evidence_beats_fdm_words(env):
    env.add({"Wyvern Print in Place/Wyvern.ctb": 100}).index().group()
    assert _pending(env, env.models()[0])["print_type"].value == "resin"


def test_no_support_is_not_fdm(env):
    env.add({"Ogre/No Support/Ogre.stl": 100, "Imp/Imp_amsterdam.stl": 100}).index().group()
    assert {_pending(env, m)["print_type"].value for m in env.models()} == {"either"}
