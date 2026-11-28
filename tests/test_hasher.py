from pathlib import Path

import pytest
from conftest import make_tree
from sqlalchemy import select

from haversack.config import Config, RootConfig
from haversack.db.engine import init_db, session_factory
from haversack.db.models import File, Location
from haversack.scan import hasher
from haversack.scan.hasher import hash_pending
from haversack.scan.scanner import scan_root, sync_roots


def _setup(tmp_path, roots):
    """roots: {name: {rel: content}}"""
    rcs = []
    for name, files in roots.items():
        src = make_tree(tmp_path / name, files)
        rcs.append(RootConfig(name=name, path=src, kind="library", priority=50))
    cfg = Config(data_dir=tmp_path / "data", roots=rcs, leftover_patterns=[])
    engine = init_db(cfg)
    session = session_factory(engine)()
    sync_roots(session, cfg)
    for name in roots:
        scan_root(session, cfg, name)
    return cfg, engine, session


@pytest.fixture
def make_env(tmp_path):
    opened = []

    def _make(roots):
        cfg, engine, session = _setup(tmp_path, roots)
        opened.append((engine, session))
        return cfg, session

    yield _make
    for engine, session in opened:
        session.close()
        engine.dispose()


def _loc(session, rel):
    return session.scalars(select(Location).where(Location.rel_path == rel)).one()


def test_identical_files_share_file(make_env):
    # 3 MiB files: c differs only in the middle, so it shares the quick fingerprint (first/last MiB).
    mib = 1024 * 1024
    same = b"x" * mib + b"m" * mib + b"z" * mib
    other = b"x" * mib + b"n" * mib + b"z" * mib
    cfg, session = make_env({"r": {"a.stl": same, "b.stl": same, "c.stl": other}})
    stats = hash_pending(session, cfg)
    assert _loc(session, "a.stl").quick_fp == _loc(session, "c.stl").quick_fp
    assert len(session.scalars(select(File)).all()) == 2
    assert _loc(session, "a.stl").file_id == _loc(session, "b.stl").file_id
    assert _loc(session, "a.stl").file_id is not None
    assert _loc(session, "c.stl").file_id != _loc(session, "a.stl").file_id
    assert stats.errors == 0 and stats.full_hashed == 3


def test_unique_size_not_full_hashed(make_env):
    cfg, session = make_env({"r": {"a.stl": 10, "b.stl": 20}})
    stats = hash_pending(session, cfg)
    loc = _loc(session, "a.stl")
    assert loc.quick_fp is not None and loc.file_id is None
    assert stats.fingerprinted == 2 and stats.full_hashed == 0
    stats = hash_pending(session, cfg, mode="all")
    assert _loc(session, "a.stl").file_id is not None
    assert stats.full_hashed == 2
    assert len(session.scalars(select(File)).all()) == 2


def test_zero_byte_not_candidate(make_env):
    cfg, session = make_env({"r": {f"d{i}/z.txt": b"" for i in range(5)}})
    stats = hash_pending(session, cfg, mode="all")
    assert session.scalars(select(File)).all() == []
    assert stats.errors == 0 and stats.fingerprinted == 0


def test_resume_skips_hashed(make_env, monkeypatch):
    same = b"z" * 50
    cfg, session = make_env({"r": {"a.stl": same, "b.stl": same, "c.stl": same, "d.stl": 7}})
    monkeypatch.setattr(hasher, "COMMIT_EVERY_FILES", 1)
    calls = []
    real = hasher.full_hash
    monkeypatch.setattr(hasher, "full_hash", lambda p: calls.append(p) or real(p))
    checks = []

    def stop_once():
        checks.append(1)
        return len(checks) == 5  # after phase 1 (4 files) + 1 full hash

    first = hash_pending(session, cfg, should_stop=stop_once)
    assert first.full_hashed == 1
    second = hash_pending(session, cfg)
    assert len(calls) == 3
    assert len(set(calls)) == 3
    assert second.full_hashed == 2
    assert all(_loc(session, n).file_id is not None for n in ("a.stl", "b.stl", "c.stl"))


def test_progress_called_per_commit_batch(make_env, monkeypatch):
    cfg, session = make_env({"r": {"a.stl": 5, "b.stl": 6, "c.stl": 7}})
    monkeypatch.setattr(hasher, "COMMIT_EVERY_FILES", 2)
    seen = []
    hash_pending(session, cfg, progress=lambda s: seen.append(s.fingerprinted))
    assert seen == [2, 3]


def test_file_vanished_before_hash(make_env, tmp_path):
    same = b"q" * 40
    cfg, session = make_env({"r": {"a.stl": same, "b.stl": same, "c.stl": same, "d.stl": 9}})
    Path(tmp_path / "r" / "a.stl").unlink()
    stats = hash_pending(session, cfg)
    assert stats.errors == 1
    assert _loc(session, "a.stl").error.startswith("FileNotFoundError")
    assert _loc(session, "b.stl").file_id == _loc(session, "c.stl").file_id
    assert _loc(session, "b.stl").file_id is not None


def test_cross_root_duplicate(make_env):
    same = b"c" * 64
    cfg, session = make_env({"A": {"m.stl": same}, "B": {"sub/m.stl": same}})
    stats = hash_pending(session, cfg)
    files = session.scalars(select(File)).all()
    assert len(files) == 1 and stats.files_created == 1
    assert len(session.scalars(select(Location).where(Location.file_id == files[0].id)).all()) == 2


def test_cli_hash(tmp_path):
    from typer.testing import CliRunner

    from haversack.cli import app

    src = make_tree(tmp_path / "src", {"a.stl": b"k" * 30, "b.stl": b"k" * 30})
    cfgfile = tmp_path / "haversack.toml"
    cfgfile.write_text(
        f'data_dir = "{(tmp_path / "data").as_posix()}"\n\n[[roots]]\nname = "lib"\npath = "{src.as_posix()}"\nkind = "library"\n'
    )
    runner = CliRunner()
    assert runner.invoke(app, ["scan", "--config", str(cfgfile)]).exit_code == 0
    result = runner.invoke(app, ["hash", "--config", str(cfgfile)])
    assert result.exit_code == 0, result.output
    assert "full_hashed=2" in result.output and "files_created=1" in result.output
