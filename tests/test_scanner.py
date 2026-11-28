import hashlib
import os

import pytest
from conftest import make_tree
from sqlalchemy import select
from typer.testing import CliRunner

from haversack.cli import app
from haversack.config import Config, RootConfig
from haversack.db.engine import init_db, session_factory
from haversack.db.models import Location, ScanRun, SourceRoot
from haversack.scan import scanner
from haversack.scan.scanner import scan_root, sync_roots
from haversack.sources.readonly import RootUnavailable

FILES = {"Heroes/a.stl": 10, "Heroes/b.obj": 20, "Terrain/c.3mf": 30}


def _config(tmp_path, src, **root_kw):
    root = RootConfig(name="lib", path=src, kind="library", priority=50, **root_kw)
    return Config(
        data_dir=tmp_path / "data", roots=[root], leftover_patterns=["_cleanup/**", "_review/**", "Uploaded/**"]
    )


@pytest.fixture
def env(tmp_path):
    src = make_tree(tmp_path / "src", FILES)
    cfg = _config(tmp_path, src, priority_overrides=[("Favorites", 100)])
    engine = init_db(cfg)
    with session_factory(engine)() as session:
        sync_roots(session, cfg)
        yield cfg, session, src
    engine.dispose()


def _locs(session):
    return {loc.rel_path: loc for loc in session.scalars(select(Location))}


def test_first_scan_inserts(env):
    cfg, session, src = env
    make_tree(src, {"Favorites/dragon.stl": 5})
    stats = scan_root(session, cfg, "lib")
    assert (stats.seen, stats.new, stats.changed, stats.unchanged, stats.missing, stats.errors) == (4, 4, 0, 0, 0, 0)
    locs = _locs(session)
    assert set(locs) == {"Heroes/a.stl", "Heroes/b.obj", "Terrain/c.3mf", "Favorites/dragon.stl"}
    assert locs["Heroes/a.stl"].priority == 50
    assert locs["Favorites/dragon.stl"].priority == 100
    assert locs["Heroes/a.stl"].kind == "mesh"
    assert locs["Heroes/a.stl"].member_path is None


def test_priority_override_matches_whole_segments_longest_wins(tmp_path):
    src = make_tree(tmp_path / "src", {"Favorites/x.stl": 1, "Favoritesx/y.stl": 1, "Favorites/Deep/z.stl": 1})
    cfg = _config(tmp_path, src, priority_overrides=[("Favorites", 100), ("Favorites/Deep", 7)])
    engine = init_db(cfg)
    with session_factory(engine)() as session:
        sync_roots(session, cfg)
        scan_root(session, cfg, "lib")
        locs = _locs(session)
    engine.dispose()
    assert locs["Favorites/x.stl"].priority == 100
    assert locs["Favoritesx/y.stl"].priority == 50
    assert locs["Favorites/Deep/z.stl"].priority == 7


def test_rescan_unchanged(env):
    cfg, session, _ = env
    scan_root(session, cfg, "lib")
    stats = scan_root(session, cfg, "lib")
    assert (stats.unchanged, stats.new, stats.changed, stats.missing) == (3, 0, 0, 0)
    root = session.scalars(select(SourceRoot)).one()
    assert root.last_scan_status == "ok"
    assert root.last_scan_at is not None


def test_changed_file_clears_fp(env):
    cfg, session, src = env
    scan_root(session, cfg, "lib")
    loc = _locs(session)["Heroes/a.stl"]
    loc.quick_fp = "x"
    loc.file_id = None
    session.commit()
    (src / "Heroes" / "a.stl").write_bytes(b"different size content")
    stats = scan_root(session, cfg, "lib")
    assert stats.changed == 1 and stats.unchanged == 2
    session.expire_all()
    loc = _locs(session)["Heroes/a.stl"]
    assert loc.quick_fp is None and loc.file_id is None
    assert loc.size == len(b"different size content")


def test_changed_file_clears_file_id(env):
    from haversack.db.models import File

    cfg, session, src = env
    scan_root(session, cfg, "lib")
    f = File(hash="h" * 64, size=10, ext="stl", kind="mesh")
    session.add(f)
    session.flush()
    loc = _locs(session)["Heroes/a.stl"]
    loc.quick_fp, loc.file_id = "x", f.id
    session.commit()
    (src / "Heroes" / "a.stl").write_bytes(b"zz")
    scan_root(session, cfg, "lib")
    session.expire_all()
    loc = _locs(session)["Heroes/a.stl"]
    assert loc.quick_fp is None and loc.file_id is None


def test_deleted_file_marked_missing(env):
    cfg, session, src = env
    scan_root(session, cfg, "lib")
    (src / "Heroes" / "b.obj").unlink()
    stats = scan_root(session, cfg, "lib")
    assert stats.missing == 1
    assert _locs(session)["Heroes/b.obj"].missing is True
    # reappearing clears the flag
    make_tree(src, {"Heroes/b.obj": 20})
    scan_root(session, cfg, "lib")
    session.expire_all()
    assert _locs(session)["Heroes/b.obj"].missing is False


def test_unavailable_root_marks_nothing_missing(env, tmp_path):
    cfg, session, src = env
    scan_root(session, cfg, "lib")
    bad = _config(tmp_path, tmp_path / "nonexistent")
    with pytest.raises(RootUnavailable):
        scan_root(session, bad, "lib")
    session.expire_all()
    assert all(not loc.missing for loc in _locs(session).values())
    runs = session.scalars(select(ScanRun).order_by(ScanRun.id)).all()
    assert [r.status for r in runs] == ["ok", "unavailable"]
    assert session.scalars(select(SourceRoot)).one().last_scan_status == "unavailable"


class _ProxyEntry:
    def __init__(self, inner, fail_names):
        self._inner = inner
        self._fail = fail_names

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def stat(self, *a, **kw):
        if self._inner.name in self._fail:
            raise PermissionError(13, "denied", self._inner.name)
        return self._inner.stat(*a, **kw)


class _ProxyIter:
    def __init__(self, inner, fail_names):
        self._inner = inner
        self._fail = fail_names

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._inner.close()

    def __iter__(self):
        return self

    def __next__(self):
        return _ProxyEntry(next(self._inner), self._fail)

    def close(self):
        self._inner.close()


def test_unreadable_file_counted_and_skipped(env, monkeypatch):
    cfg, session, _ = env
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda p: _ProxyIter(real(p), {"a.stl"}))
    stats = scan_root(session, cfg, "lib")
    assert stats.errors == 1
    assert stats.new == 2
    assert set(_locs(session)) == {"Heroes/b.obj", "Terrain/c.3mf"}
    run = session.scalars(select(ScanRun)).one()
    assert "Heroes/a.stl" in run.error_log and "PermissionError" in run.error_log


def test_unreadable_file_not_marked_missing(env, monkeypatch):
    cfg, session, _ = env
    scan_root(session, cfg, "lib")
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda p: _ProxyIter(real(p), {"a.stl"}))
    stats = scan_root(session, cfg, "lib")
    assert stats.errors == 1 and stats.missing == 0
    assert _locs(session)["Heroes/a.stl"].missing is False


def test_errored_subtree_not_marked_missing(env, monkeypatch):
    cfg, session, _ = env
    scan_root(session, cfg, "lib")
    real = os.scandir

    def fake(p):
        if os.path.basename(str(p)) == "Heroes":
            raise PermissionError(13, "denied", str(p))
        return real(p)

    monkeypatch.setattr(os, "scandir", fake)
    stats = scan_root(session, cfg, "lib")
    assert stats.errors >= 1
    assert stats.missing == 0
    locs = _locs(session)
    assert locs["Heroes/a.stl"].missing is False
    assert locs["Heroes/b.obj"].missing is False
    assert stats.unchanged == 1  # Terrain/c.3mf only


def test_leftover_flag(tmp_path):
    src = make_tree(tmp_path / "src", {"_cleanup/a.stl": 3, "Heroes/a.stl": 3})
    cfg = _config(tmp_path, src)
    engine = init_db(cfg)
    with session_factory(engine)() as session:
        sync_roots(session, cfg)
        scan_root(session, cfg, "lib")
        locs = _locs(session)
    engine.dispose()
    assert locs["_cleanup/a.stl"].is_leftover is True
    assert locs["Heroes/a.stl"].is_leftover is False


def test_commits_in_batches_and_progress(env, monkeypatch):
    cfg, session, _ = env
    monkeypatch.setattr(scanner, "COMMIT_EVERY", 2)
    seen = []
    scan_root(session, cfg, "lib", progress=lambda s: seen.append(s.seen))
    assert seen == [2, 3]


def test_sync_roots_upserts_and_disables(env):
    cfg, session, _ = env
    cfg.roots[0].priority = 77
    sync_roots(session, cfg)
    assert session.scalars(select(SourceRoot)).one().priority == 77
    cfg.roots.clear()
    sync_roots(session, cfg)
    row = session.scalars(select(SourceRoot)).one()
    assert row.enabled is False


def test_cli_scan(tmp_path):
    src = make_tree(tmp_path / "src", FILES)
    toml = tmp_path / "haversack.toml"
    toml.write_text(
        f'data_dir = "{(tmp_path / "data").as_posix()}"\n'
        f'[[roots]]\nname = "lib"\npath = "{src.as_posix()}"\nkind = "library"\n'
        f'[[roots]]\nname = "gone"\npath = "{(tmp_path / "nope").as_posix()}"\nkind = "import"\n'
    )
    runner = CliRunner()
    result = runner.invoke(app, ["scan", "--config", str(toml), "--root", "lib"])
    assert result.exit_code == 0, result.output
    assert "lib: seen=3 new=3" in result.output
    result = runner.invoke(app, ["scan", "--config", str(toml)])
    assert result.exit_code == 1
    assert "lib: seen=3 new=0" in result.output
    assert "gone" in result.output


def test_scan_leaves_sources_untouched(env):
    from haversack.scan.hasher import hash_pending

    cfg, session, src = env

    def snapshot():
        files = {}
        dirs = []
        for dirpath, dirnames, filenames in os.walk(src):
            dirs.append((os.path.relpath(dirpath, src), sorted(dirnames), sorted(filenames)))
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                st = os.stat(p)
                with open(p, "rb") as f:
                    digest = hashlib.sha256(f.read()).hexdigest()
                files[os.path.relpath(p, src)] = (st.st_size, st.st_mtime_ns, digest)
        return files, sorted(dirs)

    before = snapshot()
    scan_root(session, cfg, "lib")
    hash_pending(session, cfg, mode="all")
    assert snapshot() == before


def test_no_write_lock_held_during_walk(env, monkeypatch):
    from conftest import try_concurrent_write

    cfg, session, src = env
    scan_root(session, cfg, "lib")
    (src / "Heroes" / "new.stl").write_bytes(b"n" * 12)
    errors = []
    real = scanner.iter_entries

    def spy(root_cfg, on_error):
        for i, entry in enumerate(real(root_cfg, on_error)):
            if i == 2:  # earlier rows already reconciled, not yet committed
                errors.append(try_concurrent_write(cfg.db_path))
            yield entry

    monkeypatch.setattr(scanner, "iter_entries", spy)
    stats = scan_root(session, cfg, "lib")
    assert errors == [None]
    assert (stats.new, stats.unchanged) == (1, 3)
