import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from haversack.config import Config
from haversack.db.engine import init_db, session_factory
from haversack.db.models import ConsolidationItem, ConsolidationPlan, Location, SourceRoot


@pytest.fixture
def config(tmp_path):
    return Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[])


def test_init_creates_tables_and_wal(config):
    engine = init_db(config)
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert conn.execute(text("PRAGMA busy_timeout")).scalar() == 5000
    tables = set(inspect(engine).get_table_names())
    assert {"source_root", "file", "location", "scan_run", "job"} <= tables


def _root(session):
    root = SourceRoot(name="r", path="/x", kind="library", priority=50)
    session.add(root)
    session.flush()
    return root


def test_location_unique(config):
    engine = init_db(config)
    with session_factory(engine)() as session:
        root = _root(session)
        for _ in range(2):
            session.add(Location(root_id=root.id, rel_path="a/b.stl", member_path=None, size=1, mtime_ns=1, ext="stl", kind="mesh"))
        with pytest.raises(IntegrityError):
            session.flush()


def test_location_unique_allows_distinct_members(config):
    engine = init_db(config)
    with session_factory(engine)() as session:
        root = _root(session)
        for member in (None, "m1.stl", "m2.stl"):
            session.add(Location(root_id=root.id, rel_path="a.zip", member_path=member, size=1, mtime_ns=1, ext="stl", kind="mesh"))
        session.flush()


def test_init_idempotent(config):
    init_db(config)
    init_db(config)


def test_cli_db_init(tmp_path):
    from typer.testing import CliRunner

    from haversack.cli import app

    cfg = tmp_path / "h.toml"
    cfg.write_text(f'data_dir = "{(tmp_path / "d").as_posix()}"\n')
    result = CliRunner().invoke(app, ["db", "init", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "d" / "haversack.db").is_file()


def test_timestamps_roundtrip_aware_utc(config):
    from datetime import datetime, timedelta, timezone

    engine = init_db(config)
    factory = session_factory(engine)
    tz = timezone(timedelta(hours=5))
    written = datetime(2026, 1, 2, 3, 4, 5, tzinfo=tz)
    with factory() as session:
        root = _root(session)
        root.last_scan_at = written
        session.commit()
        root_id = root.id
    with factory() as session:
        read = session.get(SourceRoot, root_id).last_scan_at
    assert read.tzinfo is timezone.utc
    assert read == written


def test_migration_0003_creates_consolidation_tables(config):
    insp = inspect(init_db(config))
    plan_cols = {c["name"] for c in insp.get_columns("consolidation_plan")}
    assert plan_cols == {"id", "created_at", "status", "approved_at", "target", "summary"}
    item_cols = {c["name"] for c in insp.get_columns("consolidation_item")}
    assert item_cols == {
        "id", "plan_id", "root", "rel_path", "size", "mtime_ns", "kind", "dest_rel", "status",
        "src_hash", "dst_hash", "error", "copied_at", "verified_at",
    }


def _plan(session):
    plan = ConsolidationPlan(status="draft", target="T")
    session.add(plan)
    session.flush()
    return plan


def test_consolidation_item_unique(config):
    engine = init_db(config)
    with session_factory(engine)() as session:
        plan = _plan(session)
        for _ in range(2):
            session.add(ConsolidationItem(
                plan_id=plan.id, root="r", rel_path="a/b.stl", size=1, mtime_ns=1,
                kind="mesh", dest_rel="d/a/b.stl", status="planned",
            ))
        with pytest.raises(IntegrityError):
            session.flush()


def test_plan_timestamps_round_trip_utc(config):
    engine = init_db(config)
    with session_factory(engine)() as session:
        plan = _plan(session)
        session.commit()
        plan_id = plan.id
    with session_factory(engine)() as session:
        got = session.get(ConsolidationPlan, plan_id)
        assert got.created_at.tzinfo is not None
        assert got.created_at.utcoffset().total_seconds() == 0
        assert got.summary == "{}"
