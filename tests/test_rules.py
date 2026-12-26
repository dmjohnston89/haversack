import logging
import re
from importlib import resources

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from haversack.config import Config
from haversack.db.engine import init_db, session_factory
from haversack.db.models import RULE_KINDS, Rule
from haversack.intake.rules import RuleSet, active_rules, load_builtin_rules, sync_builtin_rules


@pytest.fixture
def session(tmp_path):
    engine = init_db(Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[]))
    with session_factory(engine)() as s:
        yield s


def test_builtin_toml_is_packaged():
    text = resources.files("haversack.intake").joinpath("builtin_rules.toml").read_text(encoding="utf-8")
    assert "[[rule]]" in text


def test_builtin_rules_parse():
    rules = load_builtin_rules()
    assert rules
    assert all(r["kind"] in RULE_KINDS for r in rules)
    names = [(r["kind"], r["name"]) for r in rules]
    assert len(names) == len(set(names))


def test_builtin_rules_cover_brief():
    rules = load_builtin_rules()
    by_kind = {}
    for r in rules:
        by_kind.setdefault(r["kind"], []).append(r)
    values = {str(r.get("value", "")).lower() for r in by_kind["noise_token"]}
    assert {"stl", "lychee", "chitubox", "renders", "heroes", "misc models", r"\d+mm"} <= values
    parts = {r["token"].lower() for r in by_kind["part_token"]}
    assert {"torso", "arm_l", "left arm", "wings"} <= parts
    assert {r["op"] for r in by_kind["normalize"]} >= {
        "url_decode",
        "copy_suffix",
        "site_id",
        "archive_suffix",
        "transfer_prefix",
        "date_hint",
    }


def test_init_db_syncs_builtin_rules(session):
    assert session.query(Rule).filter_by(origin="builtin").count() == len(load_builtin_rules())


def test_sync_builtin_idempotent(session):
    assert sync_builtin_rules(session) == 0
    session.commit()
    assert session.query(Rule).filter_by(origin="builtin").count() == len(load_builtin_rules())


def test_sync_adds_missing_only(session):
    victim = session.scalars(select(Rule).where(Rule.origin == "builtin")).first()
    session.delete(victim)
    session.commit()
    assert sync_builtin_rules(session) == 1


def test_sync_keeps_correction_rules(session):
    rule = Rule(kind="noise_token", payload={"name": "mine", "match": "literal", "value": "zzz", "role": "noise"}, origin="correction")
    session.add(rule)
    session.commit()
    rule_id = rule.id
    sync_builtin_rules(session)
    session.commit()
    kept = session.get(Rule, rule_id)
    assert kept is not None and kept.origin == "correction" and kept.payload["value"] == "zzz"


def test_active_rules_carry_ids(session):
    rs = active_rules(session)
    assert isinstance(rs, RuleSet)
    assert rs.noise_tokens
    for entry in rs.noise_tokens:
        rule = session.get(Rule, entry.rule_id)
        assert rule is not None and rule.kind == "noise_token"
    stl = next(e for e in rs.noise_tokens if e.value == "stl")
    assert session.get(Rule, stl.rule_id).payload["name"] == "noise-stl"
    assert {e.value for e in rs.bucket_tokens} >= {"heroes", "misc models"}
    assert {e.value for e in rs.support_tokens} >= {"presupported", "unsupported"}
    assert rs.scale_regexes and rs.scale_regexes[0].regex.search("Elf 32 mm bust").group(1) == "32"


def test_builtin_regexes_all_compile(session):
    rs = active_rules(session)
    n_regex_rules = sum(1 for r in load_builtin_rules() if r.get("match") == "regex" or r["kind"] == "normalize" and r.get("pattern"))
    compiled = [e for e in (*rs.noise_tokens, *rs.bucket_tokens, *rs.normalize) if e.regex is not None]
    compiled += list(rs.scale_regexes)
    assert len(compiled) == n_regex_rules
    assert all(isinstance(e.regex, re.Pattern) and e.regex.flags & re.IGNORECASE for e in compiled)


def test_invalid_correction_regex_is_skipped(session, caplog):
    bad = Rule(kind="noise_token", payload={"name": "bad", "match": "regex", "value": "([", "role": "noise"}, origin="correction")
    good = Rule(kind="noise_token", payload={"name": "good", "match": "regex", "value": r"^v\d+$", "role": "noise"}, origin="correction")
    session.add_all([bad, good])
    session.commit()
    with caplog.at_level(logging.WARNING):
        rs = active_rules(session)
    assert bad.id not in {e.rule_id for e in rs.noise_tokens}
    assert good.id in {e.rule_id for e in rs.noise_tokens}
    assert "bad" in caplog.text


def test_disabled_rules_excluded_and_aliases_loaded(session):
    off = Rule(kind="noise_token", payload={"name": "off", "match": "literal", "value": "qqq", "role": "noise"}, origin="correction", enabled=False)
    alias = Rule(kind="creator_alias", payload={"name": "alias-x", "pattern": "Example Minis", "pattern_type": "exact", "creator": "Example Miniatures"}, origin="seed")
    session.add_all([off, alias])
    session.commit()
    rs = active_rules(session)
    assert off.id not in {e.rule_id for e in rs.noise_tokens}
    # The seed alias sorts ahead of the builtin studio aliases.
    assert (rs.aliases[0].rule_id, rs.aliases[0].creator) == (alias.id, "Example Miniatures")
    builtin = {r.id for r in session.scalars(select(Rule).where(Rule.origin == "builtin"))}
    assert {a.rule_id for a in rs.aliases[1:]} <= builtin
    with pytest.raises(Exception):
        rs.noise_tokens = ()


def test_duplicate_builtin_rule_rejected(session):
    existing = session.scalars(select(Rule).where(Rule.origin == "builtin")).first()
    session.add(Rule(kind=existing.kind, payload=dict(existing.payload), origin="builtin"))
    with pytest.raises(IntegrityError):
        session.flush()


def test_same_name_allowed_for_non_builtin_origin(session):
    existing = session.scalars(select(Rule).where(Rule.origin == "builtin")).first()
    session.add(Rule(kind=existing.kind, payload=dict(existing.payload), origin="correction"))
    session.flush()


def test_sync_tolerates_existing_builtin_rows(session):
    before = session.query(Rule).count()
    assert sync_builtin_rules(session) == 0
    assert sync_builtin_rules(session) == 0
    assert session.query(Rule).count() == before


def test_sync_survives_stale_read(session, monkeypatch):
    # Another process already inserted every builtin rule between our read and our insert.
    before = session.query(Rule).count()
    monkeypatch.setattr(session, "scalars", lambda *a, **kw: iter(()))
    assert sync_builtin_rules(session) == 0
    monkeypatch.undo()
    assert session.query(Rule).count() == before


def test_builtin_regex_rule_ids_in_ruleset(session):
    rs = active_rules(session)
    present = {e.rule_id for e in (*rs.noise_tokens, *rs.bucket_tokens, *rs.normalize, *rs.scale_regexes) if e.regex is not None}
    expected = {
        r.id
        for r in session.scalars(select(Rule).where(Rule.origin == "builtin"))
        if r.payload.get("match") == "regex" or (r.kind == "normalize" and r.payload.get("pattern"))
    }
    assert expected and expected <= present
