import pytest
from conftest import make_tree
from sqlalchemy import select

from haversack.config import Config, RootConfig
from haversack.db.engine import init_db, session_factory
from haversack.db.models import File, Job
from haversack.jobs import queue, worker
from haversack.jobs.queue import claim_next, complete, enqueue, fail, reset_stale
from haversack.jobs.worker import JOB_HANDLERS, run_worker


@pytest.fixture(autouse=True)
def _keep_test_priority(monkeypatch):
    monkeypatch.setattr(worker, "_lower_priority", lambda: None)


@pytest.fixture
def env(tmp_path):
    cfg = Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[])
    engine = init_db(cfg)
    session = session_factory(engine)()
    yield cfg, session
    session.close()
    engine.dispose()


def _job(session, job_id):
    session.expire_all()
    return session.get(Job, job_id)


def test_enqueue_dedupes(env):
    _, session = env
    a = enqueue(session, "scan", {"root": "r", "x": 1})
    b = enqueue(session, "scan", {"x": 1, "root": "r"})
    c = enqueue(session, "scan", {"root": "other"})
    d = enqueue(session, "hash", {"root": "r", "x": 1})
    assert a.id == b.id
    assert len({a.id, c.id, d.id}) == 3
    claim_next(session)
    assert enqueue(session, "scan", {"root": "r", "x": 1}).id == a.id  # running still dedupes
    complete(session, a, {})
    assert enqueue(session, "scan", {"root": "r", "x": 1}).id != a.id  # done does not


def test_claim_order_and_atomic(env):
    _, session = env
    j1 = enqueue(session, "a", {})
    j2 = enqueue(session, "b", {})
    first = claim_next(session)
    assert first.id == j1.id and first.status == "running"
    assert first.attempts == 1 and first.started_at is not None
    assert claim_next(session).id == j2.id
    assert claim_next(session) is None


def test_claim_loses_race(env, monkeypatch):
    cfg, session = env
    job = enqueue(session, "a", {})
    other = session_factory(session.get_bind())()
    try:
        real = queue._oldest_queued
        stolen_once = []

        def stolen(s):
            found = real(s)
            if not stolen_once:
                stolen_once.append(1)
                assert claim_next(other).id == found.id  # someone else claims it first
            return found

        monkeypatch.setattr(queue, "_oldest_queued", stolen)
        assert claim_next(session) is None
        assert _job(session, job.id).status == "running"
    finally:
        other.close()


def test_failed_handler_records_error(env, monkeypatch):
    cfg, session = env

    def boom(session, config, payload, progress):
        raise RuntimeError("kaboom")

    monkeypatch.setitem(JOB_HANDLERS, "boom", boom)
    monkeypatch.setitem(JOB_HANDLERS, "ok", lambda s, c, p, pr: {"n": 5})
    bad = enqueue(session, "boom", {})
    good = enqueue(session, "ok", {})
    run_worker(cfg, once=True)
    bad = _job(session, bad.id)
    assert bad.status == "failed" and "kaboom" in bad.error and bad.finished_at is not None
    good = _job(session, good.id)
    assert good.status == "done" and good.progress == {"n": 5}


def test_unknown_kind_fails(env):
    cfg, session = env
    j = enqueue(session, "nope", {})
    run_worker(cfg, once=True)
    assert _job(session, j.id).status == "failed"


def test_reset_stale(env):
    _, session = env
    enqueue(session, "a", {})
    enqueue(session, "b", {"x": 1})
    claim_next(session)
    claim_next(session)
    assert reset_stale(session) == 2
    session.expire_all()
    assert {j.status for j in session.scalars(select(Job))} == {"queued"}
    assert reset_stale(session) == 0


def test_fail_sets_fields(env):
    _, session = env
    j = enqueue(session, "a", {})
    claim_next(session)
    fail(session, j, "nope")
    j = _job(session, j.id)
    assert (j.status, j.error) == ("failed", "nope") and j.finished_at is not None


def test_scan_job_chains_hash(tmp_path):
    src = make_tree(tmp_path / "src", {"a.stl": b"same bytes", "b.stl": b"same bytes"})
    cfg = Config(
        data_dir=tmp_path / "data",
        roots=[RootConfig(name="r", path=src, kind="library", priority=50)],
        leftover_patterns=[],
        min_dup_size=0,
    )
    engine = init_db(cfg)
    session = session_factory(engine)()
    try:
        scan = enqueue(session, "scan", {"root": "r"})
        run_worker(cfg, once=True)
        scan = _job(session, scan.id)
        assert scan.status == "done" and scan.progress["new"] == 2
        hashes = session.scalars(select(Job).where(Job.kind == "hash")).all()
        assert len(hashes) == 1 and hashes[0].payload == {"mode": "candidates"}
        assert hashes[0].status == "done"  # once=True drains handler-enqueued jobs
        assert len(session.scalars(select(File)).all()) == 1  # identical content shares one File
    finally:
        session.close()
        engine.dispose()


def test_scan_job_unavailable_root(tmp_path):
    cfg = Config(
        data_dir=tmp_path / "data",
        roots=[RootConfig(name="gone", path=tmp_path / "missing", kind="library", priority=50)],
        leftover_patterns=[],
    )
    engine = init_db(cfg)
    session = session_factory(engine)()
    try:
        j = enqueue(session, "scan", {"root": "gone"})
        run_worker(cfg, once=True)
        j = _job(session, j.id)
        assert j.status == "failed" and j.error == "RootUnavailable: gone"
        assert session.scalars(select(Job).where(Job.kind == "hash")).all() == []
    finally:
        session.close()
        engine.dispose()


def test_progress_throttled(env, monkeypatch):
    cfg, session = env
    clock = iter([0.0, 0.1, 0.2, 1.5, 1.6, 2.6, 2.7, 2.8])
    monkeypatch.setattr(worker, "monotonic", lambda: next(clock))

    seen = []

    def handler(s, c, payload, progress):
        for i in range(5):
            progress({"i": i})
            seen.append(_job(s, j.id).progress)
        return {"done": True}

    monkeypatch.setitem(JOB_HANDLERS, "p", handler)
    j = enqueue(session, "p", {})
    run_worker(cfg, once=True)
    assert seen == [{"i": 0}, {"i": 0}, {"i": 0}, {"i": 3}, {"i": 3}]  # writes at t=0 and t=1.5 only
    assert _job(session, j.id).progress == {"done": True}


def test_worker_survives_locked_database(env, monkeypatch):
    from sqlalchemy.exc import OperationalError

    cfg, session = env
    real = worker.claim_next
    calls = []

    def flaky(s):
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("UPDATE job", {}, Exception("database is locked"))
        return real(s)

    monkeypatch.setattr(worker, "claim_next", flaky)
    monkeypatch.setitem(JOB_HANDLERS, "ok", lambda s, c, p, pr: {"n": 1})
    j = enqueue(session, "ok", {})
    run_worker(cfg, once=True, poll_seconds=0)
    assert _job(session, j.id).status == "done" and len(calls) >= 2
