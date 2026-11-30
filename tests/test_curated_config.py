from pathlib import Path

import pytest
from sqlalchemy import inspect, text

from haversack.config import Config, CuratedConfig, InboxScope, load_config
from haversack.db.engine import init_db, session_factory
from haversack.intake.rules import active_rules


def _write(tmp_path, body: str):
    f = tmp_path / "haversack.toml"
    f.write_text('[[roots]]\nname = "lib"\npath = "p"\nkind = "library"\n' + body)
    return f


def test_curated_section_parses(tmp_path):
    cfg = load_config(_write(tmp_path, '[curated]\nroot = "lib"\nprefix = "Sets/D&D"\n'))
    assert cfg.curated == CuratedConfig("lib", "Sets/D&D")


def test_curated_prefix_is_cleaned(tmp_path):
    cfg = load_config(_write(tmp_path, '[curated]\nroot = "lib"\nprefix = \'\\Sets\\D&D/\'\n'))
    assert cfg.curated == CuratedConfig("lib", "Sets/D&D")


def test_curated_unknown_root_raises(tmp_path):
    with pytest.raises(ValueError, match="nope"):
        load_config(_write(tmp_path, '[curated]\nroot = "nope"\nprefix = "x"\n'))


def test_curated_dotdot_prefix_raises(tmp_path):
    with pytest.raises(ValueError):
        load_config(_write(tmp_path, '[curated]\nroot = "lib"\nprefix = "a/../b"\n'))


def test_curated_omitted_is_none(tmp_path):
    assert load_config(_write(tmp_path, "")).curated is None


def test_inbox_scope_purchased_flag(tmp_path):
    body = (
        '[[inbox.scopes]]\nroot = "lib"\nprefix = "Bought"\npurchased = true\n'
        '[[inbox.scopes]]\nroot = "lib"\nprefix = "Other"\n'
    )
    cfg = load_config(_write(tmp_path, body))
    assert cfg.inbox_scopes == [InboxScope("lib", "Bought", purchased=True), InboxScope("lib", "Other")]
    assert InboxScope("lib").purchased is False
    assert cfg.all_inbox_scopes()[0].purchased is True
    hash(cfg.inbox_scopes[0])


def test_migration_creates_tables(tmp_path):
    engine = init_db(Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[]))
    insp = inspect(engine)
    cat = {c["name"]: c for c in insp.get_columns("category")}
    assert "source" in cat
    assert {c["name"] for c in insp.get_columns("model_category")} == {"model_id", "category_id"}
    assert insp.get_pk_constraint("model_category")["constrained_columns"] == ["model_id", "category_id"]
    assert any(ix["column_names"] == ["category_id"] for ix in insp.get_indexes("model_category"))
    assert {c["name"] for c in insp.get_columns("seed_proposal")} == {
        "id", "kind", "key", "name", "role", "parent_id", "status", "merged_into_id", "applied_id", "data", "edited",
    }
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0006"


def test_category_source_defaults_manual(tmp_path):
    from haversack.db.models import Category, SeedProposal

    engine = init_db(Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[]))
    with session_factory(engine)() as s:
        s.add(Category(name="Monsters"))
        s.add(SeedProposal(kind="category", key="monsters", name="Monsters", data={"folders": []}))
        s.commit()
        assert s.query(Category).one().source == "manual"
        p = s.query(SeedProposal).one()
        assert p.status == "proposed" and p.edited is False


def test_builtin_rules_present(tmp_path):
    engine = init_db(Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[]))
    with session_factory(engine)() as s:
        rs = active_rules(s)
    names = {e.name for e in rs.normalize}
    assert {"category-curated", "purchased-curated", "creator-hash-match", "creator-patreon-dash"} <= names
    ops = {e.name: e.value for e in rs.normalize}
    assert ops["creator-patreon-dash"] == "creator_pattern"
    patreon = next(e for e in rs.normalize if e.name == "creator-patreon-dash")
    assert patreon.regex.match("Patreon - Some Name").group("name") == "Some Name"


def test_curated_keywords_path(tmp_path):
    cfg = load_config(_write(tmp_path, '[curated]\nroot = "lib"\nprefix = "x"\nkeywords = "/data/x.toml"\n'))
    assert cfg.curated.keywords == Path("/data/x.toml")
    cfg = load_config(_write(tmp_path, '[curated]\nroot = "lib"\nprefix = "x"\n'))
    assert cfg.curated.keywords is None
