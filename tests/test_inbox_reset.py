"""`haversack inbox reset`: guarded wipe of candidate models."""

import sqlite3

import pytest
from sqlalchemy import func, select
from typer.testing import CliRunner

from haversack.cli import app
from haversack.config import Config
from haversack.db.engine import init_db, session_factory
from haversack.db.models import (
    Correction, CreatorAlias, File, InboxBatch, Job, Location, Model, Rule, Suggestion, Variant, VariantFile,
)


@pytest.fixture
def env(tmp_path):
    cfg_path = tmp_path / "haversack.toml"
    data = tmp_path / "data"
    cfg_path.write_text(f'data_dir = "{data.as_posix()}"\n')
    engine = init_db(Config(data_dir=data, roots=[], leftover_patterns=[]))
    session = session_factory(engine)()
    yield session, cfg_path, data
    session.close()
    engine.dispose()


def _model(session, name, status="candidate"):
    f = File(hash=f"h-{name}", size=1, ext="stl", kind="mesh")
    m = Model(name=name, status=status, scope_key=f"r||{name}", pinned_fields=[])
    session.add_all([f, m])
    session.flush()
    v = Variant(model_id=m.id, support="unknown", edition="full")
    session.add(v)
    session.flush()
    session.add(VariantFile(variant_id=v.id, file_id=f.id, format="stl"))
    session.add(Suggestion(model_id=m.id, field="name", value=name, status="pending"))
    session.commit()
    return m


def _run(cfg_path):
    return CliRunner().invoke(app, ["inbox", "reset", "--config", str(cfg_path)])


def _counts(session):
    session.expire_all()
    return [session.scalar(select(func.count()).select_from(t)) for t in (Model, Variant, VariantFile, Suggestion, Job)]


def test_refuses_when_accepted_model_exists(env):
    session, cfg, data = env
    _model(session, "a", "accepted")
    _model(session, "b")
    before = _counts(session)
    r = _run(cfg)
    assert r.exit_code == 1 and "accepted" in r.output
    assert _counts(session) == before
    assert not (data / "backups").exists()


def test_refuses_when_ignored_model_exists(env):
    session, cfg, _ = env
    _model(session, "a", "ignored")
    assert _run(cfg).exit_code == 1


def test_refuses_when_correction_exists(env):
    session, cfg, _ = env
    _model(session, "b")
    session.add(Correction(action="rename"))
    session.commit()
    before = _counts(session)
    r = _run(cfg)
    assert r.exit_code == 1 and "correction" in r.output.lower()
    assert _counts(session) == before


def test_refuses_when_batch_exists(env):
    session, cfg, _ = env
    session.add(InboxBatch(action="accept"))
    session.commit()
    assert _run(cfg).exit_code == 1


def test_deletes_candidates_backs_up_and_enqueues_group(env):
    session, cfg, data = env
    _model(session, "a")
    _model(session, "b")
    r = _run(cfg)
    assert r.exit_code == 0, r.output
    assert _counts(session)[:4] == [0, 0, 0, 0]
    jobs = session.scalars(select(Job)).all()
    assert [(j.kind, j.payload, j.status) for j in jobs] == [("group", {}, "queued")]
    backups = list((data / "backups").glob("haversack-*.db"))
    assert len(backups) == 1 and str(backups[0]) in r.output
    conn = sqlite3.connect(backups[0])
    try:  # the backup was taken before the delete
        assert conn.execute("SELECT count(*) FROM model").fetchone()[0] == 2
    finally:
        conn.close()


def test_other_tables_untouched(env):
    session, cfg, _ = env
    _model(session, "a")
    tables = (File, Location, Rule, CreatorAlias)

    def counts():
        session.expire_all()
        return [session.scalar(select(func.count()).select_from(t)) for t in tables]

    before = counts()
    assert before[0] == 1 and before[2] > 0
    assert _run(cfg).exit_code == 0
    assert counts() == before


def test_backup_failure_aborts_before_deleting(env, monkeypatch):
    session, cfg, _ = env
    _model(session, "a")

    def boom(_cfg):
        raise OSError("disk full")

    monkeypatch.setattr("haversack.cli.backup_db", boom)
    before = _counts(session)
    r = _run(cfg)
    assert r.exit_code == 1 and "Backup failed" in r.output
    assert r.exception is None or isinstance(r.exception, SystemExit)
    assert _counts(session) == before


@pytest.mark.parametrize("kind", ["group", "unpack"])
@pytest.mark.parametrize("status", ["queued", "running"])
def test_refuses_while_group_or_unpack_job_active(env, kind, status):
    session, cfg, data = env
    _model(session, "a")
    session.add(Job(kind=kind, payload={}, status=status, attempts=0))
    session.commit()
    before = _counts(session)
    r = _run(cfg)
    assert r.exit_code == 1 and kind in r.output
    assert _counts(session) == before
    assert not (data / "backups").exists()


def test_recheck_under_lock_refuses_edit_made_during_backup(env, monkeypatch):
    session, cfg, _ = env
    m = _model(session, "a")
    from haversack.cli import backup_db as real

    def backup_then_accept(c):
        path = real(c)  # the owner accepts the model right after the pre-check, during the backup
        eng = init_db(c)
        with session_factory(eng)() as other:
            other.get(Model, m.id).status = "accepted"
            other.commit()
        eng.dispose()
        return path

    monkeypatch.setattr("haversack.cli.backup_db", backup_then_accept)
    r = _run(cfg)
    assert r.exit_code == 1 and "reviewed" in r.output
    session.expire_all()
    assert session.get(Model, m.id).status == "accepted"
