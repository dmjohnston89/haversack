import io
import os
import shutil
import stat
import subprocess
import zipfile
from pathlib import Path

import pytest
from conftest import make_tree
from sqlalchemy import select

from haversack.archives.extract import (
    SEVENZIP,
    ArchiveError,
    ArchiveTooLarge,
    extract_archive,
    volume_role,
)
from haversack.archives.unpack import unpack_pending
from haversack.config import Config, RootConfig
from haversack.db.engine import init_db, session_factory
from haversack.db.models import File, Location
from haversack.scan.hasher import hash_pending
from haversack.scan.scanner import scan_root, sync_roots

NO_7Z = shutil.which(SEVENZIP) is None
needs_7z = pytest.mark.skipif(NO_7Z, reason=f"{SEVENZIP} not installed")
BIG = 10**12  # max_bytes that never triggers


def _zip(path: Path, members: dict[str, bytes]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


def _extract(src: Path, dest: Path, **kw):
    return extract_archive(src, dest, max_bytes=kw.pop("max_bytes", BIG), min_free=kw.pop("min_free", 0))


def test_zip_extracts_members_streaming(tmp_path):
    src = _zip(tmp_path / "a.zip", {"top.stl": b"aaa", "sub/deep/x.stl": b"bbbbb", "sub/y.png": b"c"})
    dest = tmp_path / "cache" / "h1"
    res = _extract(src, dest)
    assert {m.member_path: m.size for m in res.members} == {"top.stl": 3, "sub/deep/x.stl": 5, "sub/y.png": 1}
    assert (dest / "sub" / "deep" / "x.stl").read_bytes() == b"bbbbb"
    assert res.bytes_written == 9 and res.skipped == []
    assert not dest.with_suffix(".partial").exists()
    assert all(m.mtime_ns > 0 for m in res.members)


def test_zip_slip_skipped(tmp_path):
    src = tmp_path / "evil.zip"
    with zipfile.ZipFile(src, "w") as zf:
        zf.writestr("ok.stl", b"ok")
        zf.writestr("../evil.stl", b"x")
        zf.writestr("a/../../evil2.stl", b"x")
        zf.writestr("/abs.stl", b"x")
        zf.writestr("C:/x.stl", b"x")
        zf.writestr("..\\evil3.stl", b"x")
        link = zipfile.ZipInfo("link.stl")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(link, "ok.stl")
    dest = tmp_path / "cache" / "h"
    res = _extract(src, dest)
    assert [m.member_path for m in res.members] == ["ok.stl"]
    reasons = {name.replace(chr(92), "/"): why for name, why in res.skipped}  # zipfile may normalise backslashes itself
    assert set(reasons) == {"../evil.stl", "a/../../evil2.stl", "/abs.stl", "C:/x.stl", "../evil3.stl", "link.stl"}
    assert "traversal" in reasons["../evil.stl"] and "absolute" in reasons["/abs.stl"]
    assert "drive" in reasons["C:/x.stl"] and "link" in reasons["link.stl"]
    created = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")}
    assert created == {"evil.zip", "cache", "cache/h", "cache/h/ok.stl"}
    assert sorted(p.name for p in dest.iterdir()) == ["ok.stl"]


def test_too_large_raises_and_cleans(tmp_path):
    src = _zip(tmp_path / "a.zip", {"a.stl": b"x" * 100})
    dest = tmp_path / "cache" / "h"
    with pytest.raises(ArchiveTooLarge):
        _extract(src, dest, max_bytes=10)
    assert not dest.exists() and not dest.with_suffix(".partial").exists()


def test_free_space_floor_raises(tmp_path):
    src = _zip(tmp_path / "a.zip", {"a.stl": b"x" * 10})
    with pytest.raises(ArchiveTooLarge, match="free"):
        _extract(src, tmp_path / "cache" / "h", min_free=10**18)
    assert not (tmp_path / "cache" / "h").exists()


def test_corrupt_zip_raises(tmp_path):
    src = tmp_path / "bad.zip"
    src.write_bytes(b"PK\x03\x04 this is not a zip")
    dest = tmp_path / "cache" / "h"
    with pytest.raises(ArchiveError):
        _extract(src, dest)
    assert not dest.exists() and not dest.with_suffix(".partial").exists()


def test_encrypted_zip_raises(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.stl", b"data")
    raw = bytearray(buf.getvalue())
    # set the "encrypted" bit in both the local header (offset 6) and the central directory entry
    raw[6] |= 1
    cd = raw.rfind(b"PK\x01\x02")
    raw[cd + 8] |= 1
    src = tmp_path / "enc.zip"
    src.write_bytes(bytes(raw))
    with pytest.raises(ArchiveError, match="password"):
        _extract(src, tmp_path / "cache" / "h")
    assert not (tmp_path / "cache" / "h").exists()


def test_volume_role():
    assert volume_role("a.zip") == "single"
    assert volume_role("a.part1.rar") == "first" and volume_role("a.part01.rar") == "first"
    assert volume_role("a.part2.rar") == "later" and volume_role("A.PART10.RAR") == "later"
    assert volume_role("a.7z.001") == "first" and volume_role("a.7z.002") == "later"
    assert volume_role("a.rar") == "single"


def _sevenz(args: list[str], cwd: Path):
    subprocess.run([SEVENZIP, *args], cwd=cwd, check=True, capture_output=True)


@needs_7z
def test_7z_extracts(tmp_path):
    src_dir = make_tree(tmp_path / "in", {"a.stl": 300, "sub/b.stl": 200})
    arc = tmp_path / "x.7z"
    _sevenz(["a", str(arc), "."], src_dir)
    dest = tmp_path / "cache" / "h"
    res = _extract(arc, dest)
    assert {m.member_path: m.size for m in res.members} == {"a.stl": 300, "sub/b.stl": 200}
    assert (dest / "sub" / "b.stl").read_bytes() == (src_dir / "sub" / "b.stl").read_bytes()
    assert not dest.with_suffix(".partial").exists()


@needs_7z
def test_7z_multivolume_opens_first_only(tmp_path):
    src_dir = make_tree(tmp_path / "in", {"a.stl": 3000, "b.stl": 2500})
    arc = tmp_path / "vols" / "x.7z"
    arc.parent.mkdir()
    _sevenz(["a", "-v1k", "-mx0", str(arc), "."], src_dir)
    vols = sorted(p.name for p in arc.parent.iterdir())
    assert vols[0] == "x.7z.001" and len(vols) > 2
    assert volume_role(vols[0]) == "first" and all(volume_role(v) == "later" for v in vols[1:])
    dest = tmp_path / "cache" / "h"
    res = _extract(arc.parent / vols[0], dest)
    assert {m.member_path: m.size for m in res.members} == {"a.stl": 3000, "b.stl": 2500}
    assert (dest / "a.stl").read_bytes() == (src_dir / "a.stl").read_bytes()


@needs_7z
def test_7z_encrypted_raises(tmp_path):
    src_dir = make_tree(tmp_path / "in", {"a.stl": 300})
    arc = tmp_path / "x.7z"
    _sevenz(["a", "-psecret", "-mhe=on", str(arc), "."], src_dir)
    with pytest.raises(ArchiveError):
        _extract(arc, tmp_path / "cache" / "h")
    assert not (tmp_path / "cache" / "h").exists() and not (tmp_path / "cache" / "h.partial").exists()


@needs_7z
def test_7z_corrupt_raises(tmp_path):
    arc = tmp_path / "x.7z"
    arc.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 40)
    with pytest.raises(ArchiveError):
        _extract(arc, tmp_path / "cache" / "h")
    assert not (tmp_path / "cache" / "h").exists() and not (tmp_path / "cache" / "h.partial").exists()


@needs_7z
def test_7z_too_large(tmp_path):
    src_dir = make_tree(tmp_path / "in", {"a.stl": 3000})
    arc = tmp_path / "x.7z"
    _sevenz(["a", str(arc), "."], src_dir)
    with pytest.raises(ArchiveTooLarge):
        _extract(arc, tmp_path / "cache" / "h", max_bytes=100)
    assert not (tmp_path / "cache" / "h").exists() and not (tmp_path / "cache" / "h.partial").exists()


def test_missing_7zz_raises(tmp_path, monkeypatch):
    monkeypatch.setattr("haversack.archives.extract.SEVENZIP", "7zz-does-not-exist")
    arc = tmp_path / "x.7z"
    arc.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 40)
    with pytest.raises(ArchiveError, match="7zz"):
        _extract(arc, tmp_path / "cache" / "h")


def test_7z_listing_safety(tmp_path, monkeypatch):
    """Unsafe entries in a 7zz listing reject the archive; link entries are skipped (no 7zz needed)."""
    from haversack.archives import extract

    def fake_run(args, **kw):
        listing = (
            "Path = x.7z\nType = 7z\n\n----------\n"
            "Path = ../evil.stl\nSize = 3\nFolder = -\nAttributes = A\n\n"
        )
        return subprocess.CompletedProcess(args, 0, stdout=listing, stderr="")

    monkeypatch.setattr(extract, "_run_7zz", fake_run)
    with pytest.raises(ArchiveError, match="unsafe"):
        _extract(tmp_path / "x.7z", tmp_path / "cache" / "h")
    assert not (tmp_path / "cache" / "h").exists() and not (tmp_path / "cache" / "h.partial").exists()


def test_parse_listing_flags_links():
    from haversack.archives.extract import _parse_listing

    text = (
        "Path = x.7z\nType = 7z\n\n----------\n"
        "Path = d\nFolder = +\nSize = 0\nAttributes = D drwxr-xr-x\n\n"
        "Path = d/a.stl\nFolder = -\nSize = 5\nAttributes = A -rw-r--r--\n\n"
        "Path = d/lnk\nFolder = -\nSize = 1\nAttributes = A lrwxrwxrwx\n\n"
        "Path = d/hard\nFolder = -\nSize = 5\nHard Link = d/a.stl\n\n"
        "Path = d/enc.stl\nFolder = -\nSize = 5\nEncrypted = +\n\n"
    )
    entries = _parse_listing(text)
    assert [e.path for e in entries] == ["d", "d/a.stl", "d/lnk", "d/hard", "d/enc.stl"]
    assert [e.is_dir for e in entries] == [True, False, False, False, False]
    assert [e.is_link for e in entries] == [False, False, True, True, False]
    assert [e.encrypted for e in entries] == [False, False, False, False, True]


# ---------------------------------------------------------------- unpack_pending


def _env(tmp_path, files, **cfg_kw):
    src = tmp_path / "root"
    src.mkdir(exist_ok=True)
    for rel, content in files.items():
        p = src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    cfg = Config(
        data_dir=tmp_path / "data",
        roots=[RootConfig(name="r", path=src, kind="library", priority=50)],
        leftover_patterns=["_cleanup/**"],
        min_dup_size=0,
        min_free_bytes=0,
        **cfg_kw,
    )
    engine = init_db(cfg)
    session = session_factory(engine)()
    sync_roots(session, cfg)
    scan_root(session, cfg, "r")
    return cfg, engine, session, src


@pytest.fixture
def env(tmp_path):
    made = []

    def make(files, **kw):
        cfg, engine, session, src = _env(tmp_path, files, **kw)
        made.append((engine, session))
        return cfg, session, src

    yield make
    for engine, session in made:
        session.close()
        engine.dispose()


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _members(session):
    return session.scalars(select(Location).where(Location.member_path.is_not(None)).order_by(Location.id)).all()


def _cache_dirs(cfg):
    d = cfg.data_dir / "cache" / "archives"
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


def test_unpack_pending_creates_member_locations(env):
    cfg, session, _src = env({"Heroes/a.zip": _zip_bytes({"one.stl": b"1" * 50, "dir/two.stl": b"2" * 60})})
    arc = session.scalars(select(Location).where(Location.member_path.is_(None))).one()
    stats = unpack_pending(session, cfg)
    assert (stats.archives, stats.members, stats.failed) == (1, 2, 0)
    session.refresh(arc)
    assert arc.file_id is not None
    digest = session.get(File, arc.file_id).hash
    assert _cache_dirs(cfg) == [digest]
    members = _members(session)
    assert sorted(m.member_path for m in members) == ["dir/two.stl", "one.stl"]
    for m in members:
        assert (m.root_id, m.rel_path, m.archive_location_id) == (arc.root_id, "Heroes/a.zip", arc.id)
        assert m.kind == "mesh" and m.ext == "stl" and not m.missing
    # members are hashed by the regular hasher, read from the cache
    hash_pending(session, cfg, mode="all")
    session.expire_all()
    assert all(m.file_id is not None for m in _members(session))
    assert unpack_pending(session, cfg).archives == 0
    assert len(_members(session)) == 2 and _cache_dirs(cfg) == [digest]


def test_members_inherit_leftover_and_priority(env):
    cfg, session, _src = env({"_cleanup/a.zip": _zip_bytes({"one.stl": b"1" * 50}), "b.zip": _zip_bytes({"two.stl": b"2" * 50})})
    for loc in session.scalars(select(Location)):
        loc.priority = 77 if loc.rel_path == "b.zip" else 12
    session.commit()
    unpack_pending(session, cfg)
    got = {m.rel_path: (m.is_leftover, m.priority) for m in _members(session)}
    assert got == {"_cleanup/a.zip": (True, 12), "b.zip": (False, 77)}


def test_same_hash_archive_extracted_once(env, monkeypatch):
    data = _zip_bytes({"one.stl": b"1" * 50, "two.stl": b"2" * 50})
    cfg, session, _src = env({"a/x.zip": data, "b/y.zip": data})
    calls = []
    from haversack.archives import unpack as unpack_mod

    real = unpack_mod.extract_archive
    monkeypatch.setattr(unpack_mod, "extract_archive", lambda *a, **k: calls.append(a) or real(*a, **k))
    stats = unpack_pending(session, cfg)
    assert len(calls) == 1 and stats.archives == 1
    assert len(_cache_dirs(cfg)) == 1
    by_rel = {}
    for m in _members(session):
        by_rel.setdefault(m.rel_path, []).append(m.member_path)
    assert {k: sorted(v) for k, v in by_rel.items()} == {"a/x.zip": ["one.stl", "two.stl"], "b/y.zip": ["one.stl", "two.stl"]}


def test_nested_archive_one_level(env):
    innermost = _zip_bytes({"deep.stl": b"d" * 40})
    middle = _zip_bytes({"mid.stl": b"m" * 40, "inner.zip": innermost})
    outer = _zip_bytes({"top.stl": b"t" * 40, "pack/middle.zip": middle})
    cfg, session, _src = env({"o.zip": outer})
    stats = unpack_pending(session, cfg)
    assert stats.failed == 0
    got = {m.member_path: m for m in _members(session)}
    assert set(got) == {"top.stl", "pack/middle.zip", "pack/middle.zip/mid.stl", "pack/middle.zip/inner.zip"}
    assert len(_cache_dirs(cfg)) == 2  # outer and middle; the innermost is recorded, not unpacked
    middle_loc = got["pack/middle.zip"]
    assert got["pack/middle.zip/mid.stl"].archive_location_id == middle_loc.id
    assert got["pack/middle.zip/inner.zip"].kind == "archive"
    assert not any(m.member_path.startswith("pack/middle.zip/inner.zip/") for m in got.values())
    # a second run (and the hasher) leave it at one level
    unpack_pending(session, cfg)
    hash_pending(session, cfg, mode="all")
    assert len(_cache_dirs(cfg)) == 2
    assert not any("deep.stl" in m.member_path for m in _members(session))
    mid_member = session.scalars(select(Location).where(Location.member_path == "pack/middle.zip/mid.stl")).one()
    assert mid_member.file_id is not None and mid_member.error is None


def test_bad_archive_recorded_and_job_continues(env):
    cfg, session, _src = env({"a_bad.zip": b"PK\x03\x04 junk", "b_good.zip": _zip_bytes({"one.stl": b"1" * 50})})
    stats = unpack_pending(session, cfg)
    assert (stats.archives, stats.failed) == (1, 1)
    bad = session.scalars(select(Location).where(Location.rel_path == "a_bad.zip")).one()
    assert bad.unpack_error and not bad.unpack_retryable and bad.unpack_attempted_at is not None and bad.error is None
    assert [m.rel_path for m in _members(session)] == ["b_good.zip"]
    assert unpack_pending(session, cfg).failed == 0  # recorded failures are not retried every run


def test_too_large_archive_marked_failed(env):
    cfg, session, _src = env({"a.zip": _zip_bytes({"one.stl": b"1" * 500})}, max_unpack_bytes=100)
    stats = unpack_pending(session, cfg)
    assert stats.failed == 1 and stats.archives == 0
    loc = session.scalars(select(Location)).one()
    assert "too large" in loc.unpack_error.lower() and not loc.unpack_retryable
    assert _cache_dirs(cfg) == []


def test_later_volumes_covered_not_extracted(env):
    cfg, session, _src = env({"set.part2.rar": b"Rar!" + b"\x00" * 20, "set.part3.rar": b"Rar!" + b"\x00" * 20})
    stats = unpack_pending(session, cfg)
    assert (stats.archives, stats.failed, stats.covered) == (0, 0, 2)
    assert all(loc.unpack_error is None for loc in session.scalars(select(Location)))


def test_changed_archive_marks_old_members_missing(env, tmp_path):
    cfg, session, src = env({"a.zip": _zip_bytes({"one.stl": b"1" * 50})})
    unpack_pending(session, cfg)
    (src / "a.zip").write_bytes(_zip_bytes({"two.stl": b"2" * 50}))
    os.utime(src / "a.zip", ns=(1, (src / "a.zip").stat().st_mtime_ns + 10**10))
    scan_root(session, cfg, "r")
    unpack_pending(session, cfg)
    state = {m.member_path: m.missing for m in _members(session)}
    assert state == {"one.stl": True, "two.stl": False}


def _snapshot(base):
    return {
        p.relative_to(base).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns) for p in base.rglob("*") if p.is_file()
    }


def test_sources_untouched(env):
    inner = _zip_bytes({"deep.stl": b"d" * 40})
    cfg, session, src = env({
        "a.zip": _zip_bytes({"one.stl": b"1" * 50, "n.zip": inner}),
        "bad.zip": b"PK\x03\x04 junk",
        "plain/x.stl": b"x" * 10,
    })
    before = _snapshot(src)
    dirs_before = sorted(p.relative_to(src).as_posix() for p in src.rglob("*"))
    unpack_pending(session, cfg)
    hash_pending(session, cfg, mode="all")
    assert _snapshot(src) == before
    assert sorted(p.relative_to(src).as_posix() for p in src.rglob("*")) == dirs_before
    assert not any(p.suffix == ".partial" for p in (cfg.data_dir / "cache" / "archives").iterdir())


def test_scan_job_chains_unpack_then_hash(tmp_path):
    from haversack.db.models import Job
    from haversack.jobs.queue import enqueue
    from haversack.jobs.worker import run_worker

    src = tmp_path / "src"
    (src / "d").mkdir(parents=True)
    (src / "d" / "a.zip").write_bytes(_zip_bytes({"one.stl": b"1" * 50, "two.stl": b"2" * 50}))
    (src / "d" / "plain.stl").write_bytes(b"p" * 50)
    cfg = Config(
        data_dir=tmp_path / "data",
        roots=[RootConfig(name="r", path=src, kind="library", priority=50)],
        leftover_patterns=[], min_dup_size=0, min_free_bytes=0,
    )
    engine = init_db(cfg)
    session = session_factory(engine)()
    try:
        enqueue(session, "scan", {"root": "r"})
        run_worker(cfg, once=True)
        jobs = session.scalars(select(Job).order_by(Job.id)).all()
        assert [j.kind for j in jobs] == ["scan", "unpack", "hash"] and {j.status for j in jobs} == {"done"}
        assert jobs[1].progress["archives"] == 1 and jobs[1].progress["members"] == 2
        members = _members(session)
        assert len(members) == 2 and all(m.quick_fp is not None for m in members)  # fingerprinted from the cache
        # a rescan with nothing new does not queue another unpack
        enqueue(session, "scan", {"root": "r"})
        run_worker(cfg, once=True)
        assert [j.kind for j in session.scalars(select(Job).order_by(Job.id))].count("unpack") == 1
    finally:
        session.close()
        engine.dispose()


def test_config_unpack_limits(tmp_path):
    from haversack.config import load_config

    f = tmp_path / "haversack.toml"
    f.write_text('data_dir = "data"\n', encoding="utf-8")
    cfg = load_config(f)
    assert (cfg.max_unpack_bytes, cfg.min_free_bytes) == (20 * 1024**3, 10 * 1024**3)
    f.write_text('data_dir = "data"\nmax_unpack_bytes = 5\nmin_free_bytes = 7\n', encoding="utf-8")
    cfg = load_config(f)
    assert (cfg.max_unpack_bytes, cfg.min_free_bytes) == (5, 7)


# ---------------------------------------------------------------- review fixes


def test_unpack_failure_survives_hashing(env):
    cfg, session, _src = env({"bad.zip": b"PK\x03\x04 junk", "good.zip": _zip_bytes({"one.stl": b"1" * 50})})
    unpack_pending(session, cfg)
    hash_pending(session, cfg, mode="all")
    session.expire_all()
    bad = session.scalars(select(Location).where(Location.rel_path == "bad.zip")).one()
    assert bad.unpack_error and bad.file_id is not None
    assert unpack_pending(session, cfg).failed == 0  # not retried by accident


def _fake_listing(monkeypatch, listing, rc=0):
    from haversack.archives import extract

    monkeypatch.setattr(
        extract, "_run_7zz", lambda args, **kw: subprocess.CompletedProcess(args, rc, stdout=listing, stderr="")
    )

    def no_extract(*a, **k):
        raise AssertionError("7zz x must not run")

    monkeypatch.setattr(extract.subprocess, "Popen", no_extract)


@pytest.mark.parametrize("listing,rc", [
    ("Path = x.7z\nType = 7z\n", 0),  # no separator
    ("Path = x.7z\n\n----------\n", 0),  # no entries
    ("Path = x.7z\n\n----------\nPath = a.stl\nSize = 3\n\n", 1),  # exit code 1
    ("Path = x.7z\n\n----------\nPath = a.stl\nSize = 3\n\n", 2),
])
def test_7z_unusable_listing_never_extracts(tmp_path, monkeypatch, listing, rc):
    _fake_listing(monkeypatch, listing, rc)
    with pytest.raises(ArchiveError):
        _extract(tmp_path / "x.7z", tmp_path / "cache" / "h")
    assert not (tmp_path / "cache" / "h").exists() and not (tmp_path / "cache" / "h.partial").exists()


@pytest.mark.parametrize("extra", ["Symbolic Link = a.stl", "Hard Link = a.stl", "Attributes = A lrwxrwxrwx"])
def test_7z_links_reject_archive(tmp_path, monkeypatch, extra):
    _fake_listing(
        monkeypatch, f"Path = x.7z\n\n----------\nPath = a.stl\nSize = 3\n\nPath = l.stl\nSize = 1\n{extra}\n\n"
    )
    with pytest.raises(ArchiveError, match="archive contains links"):
        _extract(tmp_path / "x.7z", tmp_path / "cache" / "h")
    assert not (tmp_path / "cache" / "h.partial").exists()


def test_7z_extra_files_rejected(tmp_path, monkeypatch):
    from haversack.archives import extract

    monkeypatch.setattr(
        extract, "_run_7zz",
        lambda args, **kw: subprocess.CompletedProcess(
            args, 0, stdout="Path = x.7z\n\n----------\nPath = a.stl\nSize = 3\nFolder = -\n\n", stderr=""
        ),
    )

    class FakePopen:
        def __init__(self, args, **kw):
            out = Path(next(a for a in args if a.startswith("-o"))[2:])
            (out / "a.stl").write_bytes(b"abc")
            (out / "unlisted.stl").write_bytes(b"zzz")
            self.returncode = 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(extract.subprocess, "Popen", FakePopen)
    with pytest.raises(ArchiveError, match="not in the listing"):
        _extract(tmp_path / "x.7z", tmp_path / "cache" / "h")
    assert not (tmp_path / "cache" / "h").exists() and not (tmp_path / "cache" / "h.partial").exists()


def test_zip_mid_path_drive_rejected_before_mkdir(tmp_path):
    src = tmp_path / "evil.zip"
    with zipfile.ZipFile(src, "w") as zf:
        zf.writestr("ok.stl", b"ok")
        zf.writestr("a/C:/evil/x.stl", b"x")
        zf.writestr("b/D:evil.stl", b"x")
    res = _extract(src, tmp_path / "cache" / "h")
    assert [m.member_path for m in res.members] == ["ok.stl"]
    assert {n for n, _ in res.skipped} == {"a/C:/evil/x.stl", "b/D:evil.stl"}
    assert all("drive" in why for _, why in res.skipped)
    assert sorted(p.name for p in (tmp_path / "cache" / "h").iterdir()) == ["ok.stl"]


def test_scan_marks_members_missing_when_archive_deleted_or_changed(env):
    inner = _zip_bytes({"deep.stl": b"d" * 40})
    cfg, session, src = env({
        "a.zip": _zip_bytes({"top.stl": b"t" * 40, "n.zip": inner}),
        "b.zip": _zip_bytes({"x.stl": b"x" * 40}),
    })
    unpack_pending(session, cfg)
    assert len(_members(session)) == 4 and not any(m.missing for m in _members(session))
    (src / "a.zip").unlink()
    scan_root(session, cfg, "r")
    session.expire_all()
    state = {(m.rel_path, m.member_path): m.missing for m in _members(session)}
    assert state[("a.zip", "top.stl")] and state[("a.zip", "n.zip")] and state[("a.zip", "n.zip/deep.stl")]
    assert state[("b.zip", "x.stl")] is False
    # a changed archive retires its old members until it is unpacked again
    (src / "b.zip").write_bytes(_zip_bytes({"y.stl": b"y" * 45}))
    scan_root(session, cfg, "r")
    session.expire_all()
    assert {m.member_path: m.missing for m in _members(session) if m.rel_path == "b.zip"} == {"x.stl": True}
    unpack_pending(session, cfg)
    session.expire_all()
    got = {m.member_path: m.missing for m in _members(session) if m.rel_path == "b.zip"}
    assert got == {"x.stl": True, "y.stl": False}


def test_deleted_archive_that_returns_is_unpacked_again(env):
    cfg, session, src = env({"a.zip": _zip_bytes({"top.stl": b"t" * 40})})
    unpack_pending(session, cfg)
    data = (src / "a.zip").read_bytes()
    stamp = (src / "a.zip").stat().st_mtime_ns
    (src / "a.zip").unlink()
    scan_root(session, cfg, "r")
    (src / "a.zip").write_bytes(data)
    os.utime(src / "a.zip", ns=(stamp, stamp))
    stats = scan_root(session, cfg, "r")
    assert stats.archives_touched == 1
    unpack_pending(session, cfg)
    session.expire_all()
    assert [m.missing for m in _members(session)] == [False]


def test_volume_role_names():
    assert volume_role("a.zip.001") == "first" and volume_role("a.zip.002") == "later"
    assert volume_role("a.r00") == "later" and volume_role("a.R17") == "later"
    assert volume_role("a.rar") == "single"


@needs_7z
def test_split_volumes_unpacked_from_first_only(tmp_path):
    src_dir = make_tree(tmp_path / "in", {"a.stl": 3000, "b.stl": 2500})
    arc = tmp_path / "root" / "sets" / "x.7z"
    arc.parent.mkdir(parents=True)
    _sevenz(["a", "-v1k", "-mx0", str(arc), "."], src_dir)
    vols = sorted(p.name for p in arc.parent.iterdir())
    exts = {v.rsplit(".", 1)[1] for v in vols}
    cfg = Config(
        data_dir=tmp_path / "data",
        roots=[RootConfig(name="r", path=tmp_path / "root", kind="library", priority=50, extensions=exts)],
        leftover_patterns=[], min_dup_size=0, min_free_bytes=0,
    )
    engine = init_db(cfg)
    session = session_factory(engine)()
    try:
        sync_roots(session, cfg)
        scan_root(session, cfg, "r")
        assert all(loc.kind == "other" for loc in session.scalars(select(Location)))
        stats = unpack_pending(session, cfg)
        assert (stats.archives, stats.failed, stats.covered) == (1, 0, len(vols) - 1)
        assert sorted(m.member_path for m in _members(session)) == ["a.stl", "b.stl"]
        assert {m.rel_path for m in _members(session)} == {"sets/x.7z.001"}
        assert unpack_pending(session, cfg).archives == 0
    finally:
        session.close()
        engine.dispose()


@needs_7z
def test_missing_volume_is_retryable(tmp_path):
    src_dir = make_tree(tmp_path / "in", {"a.stl": 3000, "b.stl": 2500})
    arc = tmp_path / "vols" / "x.7z"
    arc.parent.mkdir()
    _sevenz(["a", "-v1k", "-mx0", str(arc), "."], src_dir)
    (arc.parent / "x.7z.002").unlink()
    with pytest.raises(ArchiveError) as ei:
        _extract(arc.parent / "x.7z.001", tmp_path / "cache" / "h")
    assert ei.value.retryable


def test_transient_failures_retry_permanent_do_not(env, monkeypatch):
    from haversack.archives import unpack as unpack_mod

    cfg, session, _src = env({
        "a_free.zip": _zip_bytes({"one.stl": b"1" * 50}),
        "b_perm.zip": _zip_bytes({"two.stl": b"2" * 50}),
    })
    real = unpack_mod.extract_archive
    calls = []

    def flaky(path, dest, **kw):
        calls.append(path.name)
        if path.name == "a_free.zip":
            raise ArchiveError("not enough free space", retryable=True)
        if path.name == "b_perm.zip":
            raise ArchiveError("corrupt thing")
        return real(path, dest, **kw)

    monkeypatch.setattr(unpack_mod, "extract_archive", flaky)
    assert unpack_pending(session, cfg).failed == 2
    rows = {loc.rel_path: loc for loc in session.scalars(select(Location))}
    assert rows["a_free.zip"].unpack_retryable and not rows["b_perm.zip"].unpack_retryable
    calls.clear()
    assert unpack_pending(session, cfg).failed == 1
    assert calls == ["a_free.zip"]  # only the transient failure is retried
    monkeypatch.setattr(unpack_mod, "extract_archive", real)
    assert unpack_pending(session, cfg).archives == 1
    session.expire_all()
    a = session.scalars(select(Location).where(Location.rel_path == "a_free.zip", Location.member_path.is_(None))).one()
    assert a.unpack_error is None and not a.unpack_retryable


def test_free_space_and_missing_7zz_are_retryable(tmp_path, monkeypatch):
    src = _zip(tmp_path / "a.zip", {"a.stl": b"x" * 10})
    with pytest.raises(ArchiveTooLarge) as ei:
        _extract(src, tmp_path / "c1" / "h", min_free=10**18)
    assert ei.value.retryable
    with pytest.raises(ArchiveTooLarge) as ei:
        _extract(src, tmp_path / "c2" / "h", max_bytes=1)
    assert not ei.value.retryable
    monkeypatch.setattr("haversack.archives.extract.SEVENZIP", "7zz-does-not-exist")
    arc = tmp_path / "x.7z"
    arc.write_bytes(b"7z" * 20)
    with pytest.raises(ArchiveError) as ei:
        _extract(arc, tmp_path / "c3" / "h")
    assert ei.value.retryable


def test_db_error_while_syncing_fails_only_that_archive(env, monkeypatch):
    from haversack.archives import unpack as unpack_mod

    cfg, session, _src = env({
        "a.zip": _zip_bytes({"one.stl": b"1" * 50}),
        "b.zip": _zip_bytes({"two.stl": b"2" * 50}),
    })
    real = unpack_mod._sync_members
    state = {"n": 0}

    def boom(session_, stats, loc, infos):
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("db exploded")
        return real(session_, stats, loc, infos)

    monkeypatch.setattr(unpack_mod, "_sync_members", boom)
    stats = unpack_pending(session, cfg)
    assert stats.failed == 1
    rows = {loc.rel_path: loc for loc in session.scalars(select(Location).where(Location.member_path.is_(None)))}
    assert "db exploded" in rows["a.zip"].unpack_error and rows["b.zip"].unpack_error is None
    assert [m.rel_path for m in _members(session)] == ["b.zip"]


def test_hasher_counts_members_without_archive_hash(env):
    cfg, session, _src = env({"a.zip": _zip_bytes({"one.stl": b"1" * 50})})
    unpack_pending(session, cfg)
    arc = session.scalars(select(Location).where(Location.member_path.is_(None))).one()
    arc.file_id = None
    session.commit()
    stats = hash_pending(session, cfg, mode="all")
    assert stats.members_unresolved >= 1


# ---------------------------------------------------------------- review round 2


def _split_env(tmp_path, names):
    cfg = Config(
        data_dir=tmp_path / "data",
        roots=[RootConfig(name="r", path=tmp_path / "root", kind="library", priority=50, extensions={"001", "002", "stl"})],
        leftover_patterns=[], min_dup_size=0, min_free_bytes=0,
    )
    engine = init_db(cfg)
    session = session_factory(engine)()
    sync_roots(session, cfg)
    return cfg, engine, session


def test_scan_of_split_set_counts_as_archive_and_retires_members(tmp_path):
    root = tmp_path / "root"
    make_tree(root, {"sets/x.7z.001": 40, "sets/x.7z.002": 30, "plain.stl": 5})
    cfg, engine, session = _split_env(tmp_path, None)
    try:
        assert scan_root(session, cfg, "r").archives_touched == 2  # both volumes are part of a set
        assert scan_root(session, cfg, "r").archives_touched == 0
        first = session.scalars(select(Location).where(Location.rel_path == "sets/x.7z.001")).one()
        session.add(Location(
            root_id=first.root_id, rel_path=first.rel_path, member_path="m.stl", archive_location_id=first.id,
            size=1, mtime_ns=1, ext="stl", kind="mesh",
        ))
        session.commit()
        (root / "sets" / "x.7z.001").write_bytes(b"changed" * 10)
        assert scan_root(session, cfg, "r").archives_touched == 1
        assert session.scalars(select(Location).where(Location.member_path == "m.stl")).one().missing is True
    finally:
        session.close()
        engine.dispose()


def test_later_volume_arriving_retriggers_retryable_failure(tmp_path):
    root = tmp_path / "root"
    src_dir = make_tree(tmp_path / "in", {"a.stl": 3000, "b.stl": 2500})
    arc = tmp_path / "vols" / "x.7z"
    arc.parent.mkdir()
    if NO_7Z:
        pytest.skip("7zz not installed")
    _sevenz(["a", "-v1k", "-mx0", str(arc), "."], src_dir)
    vols = sorted(p.name for p in arc.parent.iterdir())
    root.mkdir()
    withheld = vols[1]
    for v in vols:
        if v != withheld:
            shutil.copy(arc.parent / v, root / v)
    exts = {v.rsplit(".", 1)[1] for v in vols}
    cfg = Config(
        data_dir=tmp_path / "data",
        roots=[RootConfig(name="r", path=root, kind="library", priority=50, extensions=exts)],
        leftover_patterns=[], min_dup_size=0, min_free_bytes=0,
    )
    engine = init_db(cfg)
    session = session_factory(engine)()
    try:
        sync_roots(session, cfg)
        scan_root(session, cfg, "r")
        assert unpack_pending(session, cfg).failed == 1
        first = session.scalars(select(Location).where(Location.rel_path == "x.7z.001")).one()
        assert first.unpack_retryable
        shutil.copy(arc.parent / withheld, root / withheld)
        assert scan_root(session, cfg, "r").archives_touched == 1  # the arriving volume
        stats = unpack_pending(session, cfg)
        assert (stats.archives, stats.failed) == (1, 0)
        assert sorted(m.member_path for m in _members(session)) == ["a.stl", "b.stl"]
    finally:
        session.close()
        engine.dispose()


def test_transient_db_and_os_errors_are_retryable(env, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from haversack.archives import unpack as unpack_mod

    cfg, session, _src = env({"a.zip": _zip_bytes({"one.stl": b"1" * 50})})
    real = unpack_mod._sync_members

    def locked(*a, **k):
        raise OperationalError("UPDATE", {}, Exception("database is locked"))

    monkeypatch.setattr(unpack_mod, "_sync_members", locked)
    assert unpack_pending(session, cfg).failed == 1
    arc = session.scalars(select(Location).where(Location.member_path.is_(None))).one()
    assert arc.unpack_retryable
    monkeypatch.setattr(unpack_mod, "_sync_members", real)
    assert unpack_pending(session, cfg).failed == 0
    assert _members(session)


def test_enospc_during_extraction_is_retryable(tmp_path, monkeypatch):
    import errno

    from haversack.archives import extract

    src = _zip(tmp_path / "a.zip", {"a.stl": b"x" * 10})

    def full(*a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(extract, "_check_budget", lambda *a, **k: None)
    monkeypatch.setattr(extract.zipfile.ZipFile, "open", full)
    with pytest.raises(ArchiveError) as ei:
        _extract(src, tmp_path / "cache" / "h")
    assert ei.value.retryable
    assert not (tmp_path / "cache" / "h.partial").exists()


def test_changed_nested_archive_member_resets_unpack_failure(env):
    bad_inner = b"PK\x03\x04 junk"
    cfg, session, _src = env({"o.zip": _zip_bytes({"n.zip": bad_inner})})
    unpack_pending(session, cfg)
    child = session.scalars(select(Location).where(Location.member_path == "n.zip")).one()
    assert child.unpack_error and not child.unpack_retryable
    from haversack.archives import unpack as unpack_mod
    from haversack.archives.extract import MemberInfo

    unpack_mod._sync_members(
        session, unpack_mod.UnpackStats(),
        session.scalars(select(Location).where(Location.member_path.is_(None))).one(),
        [MemberInfo("n.zip", child.size + 1, child.mtime_ns + 1)],
    )
    session.commit()
    session.refresh(child)
    assert child.unpack_error is None and child.unpack_attempted_at is None and not child.unpack_retryable


# ---------------------------------------------------------------- listing parser hardening


def _listing(*blocks: str) -> str:
    return "Path = x.7z\nType = 7z\n\n----------\n" + "".join(b + "\n\n" for b in blocks)


@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\x85", "\x1c", "\x1d", "\x1e"])
def test_parse_listing_rejects_separator_in_name(sep):
    """A name holding a character str.splitlines() treats as a line break must not fake a block break."""
    from haversack.archives.extract import _parse_listing

    text = _listing(f"Path = a{sep}{sep}b.stl\nFolder = -\nSize = 1\nSymbolic Link = /etc/passwd\nAttributes = A lrwxrwxrwx")
    with pytest.raises(ArchiveError, match="invalid"):
        _parse_listing(text)


def test_parse_listing_rejects_block_without_path():
    from haversack.archives.extract import _parse_listing

    with pytest.raises(ArchiveError, match="Path"):
        _parse_listing(_listing("Path = a.stl\nSize = 1", "Size = 2\nAttributes = A lrwxrwxrwx"))


def test_parse_listing_rejects_control_chars_and_strips_cr():
    from haversack.archives.extract import _parse_listing

    with pytest.raises(ArchiveError, match="invalid"):
        _parse_listing(_listing("Path = a\x07b.stl\nSize = 1"))
    crlf = "Path = x.7z\r\n\r\n----------\r\nPath = a.stl\r\nSize = 4\r\nAttributes = A lrwxrwxrwx\r\n\r\n"
    entries = _parse_listing(crlf)
    assert [(e.path, e.size, e.is_link) for e in entries] == [("a.stl", 4, True)]


def test_parse_listing_rejects_duplicate_keys():
    from haversack.archives.extract import _parse_listing

    with pytest.raises(ArchiveError):
        _parse_listing(_listing("Path = a.stl\nSize = 1\nPath = b.stl"))


def test_colon_in_name_allowed_off_windows(monkeypatch):
    from haversack.archives import extract

    monkeypatch.setattr(extract, "_WINDOWS", False)
    assert extract._unsafe_reason("Behir: Body.stl") is None
    assert extract._unsafe_reason("a/Part 1: Head.stl") is None
    assert "drive" in extract._unsafe_reason("C:/x.stl")
    assert "drive" in extract._unsafe_reason("C:x.stl")
    assert "drive" in extract._unsafe_reason("a/C:/x.stl")
    assert extract._unsafe_reason("a/../../x.stl") == "path traversal"
    assert extract._unsafe_reason("a\u2028b.stl") == "invalid name"
    monkeypatch.setattr(extract, "_WINDOWS", True)
    assert "drive" in extract._unsafe_reason("Behir: Body.stl")


def test_zip_colon_member_extracted_off_windows(tmp_path, monkeypatch):
    from haversack.archives import extract

    if os.name == "nt":
        pytest.skip("a colon cannot appear in a Windows file name")
    monkeypatch.setattr(extract, "_WINDOWS", False)
    src = _zip(tmp_path / "a.zip", {"Behir: Body.stl": b"abc"})
    res = _extract(src, tmp_path / "cache" / "h")
    assert [m.member_path for m in res.members] == ["Behir: Body.stl"] and res.skipped == []


def _unsupported_zip_open(*a, **k):
    raise NotImplementedError("That compression method is not supported")


def test_zip_unsupported_method_falls_back_to_7z(tmp_path, monkeypatch):
    """Deflate64 / PPMd raise NotImplementedError in zipfile: the archive goes to the 7-Zip binary instead."""
    from haversack.archives import extract

    src = _zip(tmp_path / "a.zip", {"a.stl": b"abc"})
    monkeypatch.setattr(extract.zipfile.ZipFile, "open", _unsupported_zip_open)
    calls = []

    def fake_7z(src_, tmp, max_bytes, min_free):
        calls.append(src_)
        assert list(tmp.iterdir()) == []  # the zip attempt left nothing behind
        (tmp / "a.stl").write_bytes(b"abc")
        return extract.ExtractResult(members=extract.list_members(tmp), bytes_written=3)

    monkeypatch.setattr(extract, "_extract_7z", fake_7z)
    res = _extract(src, tmp_path / "cache" / "h")
    assert calls == [src] and [m.member_path for m in res.members] == ["a.stl"]
    assert (tmp_path / "cache" / "h" / "a.stl").read_bytes() == b"abc"


@needs_7z
def test_zip_unsupported_method_fallback_real_7z(tmp_path, monkeypatch):
    from haversack.archives import extract

    src = _zip(tmp_path / "a.zip", {"d/a.stl": b"abc", "b.stl": b"zz"})
    monkeypatch.setattr(extract.zipfile.ZipFile, "open", _unsupported_zip_open)
    res = _extract(src, tmp_path / "cache" / "h")
    assert {m.member_path: m.size for m in res.members} == {"d/a.stl": 3, "b.stl": 2}


def test_7z_binary_from_env():
    """HAVERSACK_7Z_BIN picks the 7-Zip binary (checked in a fresh interpreter: reloading would split classes)."""
    import sys

    code = "from haversack.archives import extract; print(extract.SEVENZIP)"
    for value, expected in (("7z", "7z"), ("", "7zz")):
        env = {**os.environ, "HAVERSACK_7Z_BIN": value}
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
        assert out.stdout.strip() == expected


# ---------------------------------------------------------------- unpack triggers for already-indexed archives


def _worker_env(tmp_path, files):
    src = make_tree(tmp_path / "src", files)
    cfg = Config(
        data_dir=tmp_path / "data",
        roots=[RootConfig(name="r", path=src, kind="library", priority=50)],
        leftover_patterns=[], min_dup_size=0, min_free_bytes=0,
    )
    engine = init_db(cfg)
    session = session_factory(engine)()
    sync_roots(session, cfg)
    scan_root(session, cfg, "r")  # indexed before archives were unpacked: no unpack job was ever queued
    return cfg, engine, session


def _kinds(session):
    from haversack.db.models import Job

    session.expire_all()
    return [j.kind for j in session.scalars(select(Job).order_by(Job.id))]


def test_unchanged_rescan_unpacks_already_indexed_archive(tmp_path):
    from haversack.jobs.queue import enqueue
    from haversack.jobs.worker import run_worker

    cfg, engine, session = _worker_env(tmp_path, {"a.zip": _zip_bytes({"one.stl": b"1" * 50})})
    try:
        enqueue(session, "scan", {"root": "r"})
        run_worker(cfg, once=True)
        assert [m.member_path for m in _members(session)] == ["one.stl"]
        assert _kinds(session).count("unpack") == 1
        enqueue(session, "scan", {"root": "r"})  # unpacked now: nothing more to do
        run_worker(cfg, once=True)
        assert _kinds(session).count("unpack") == 1
    finally:
        session.close()
        engine.dispose()


def test_hash_job_unpacks_never_attempted_archive(tmp_path):
    from haversack.jobs.queue import enqueue
    from haversack.jobs.worker import run_worker

    cfg, engine, session = _worker_env(tmp_path, {"a.zip": _zip_bytes({"one.stl": b"1" * 50})})
    try:
        enqueue(session, "hash", {"mode": "candidates"})
        run_worker(cfg, once=True)
        assert [m.member_path for m in _members(session)] == ["one.stl"]
        assert _kinds(session) == ["hash", "unpack", "hash"]
    finally:
        session.close()
        engine.dispose()


def test_retryable_failure_retried_on_next_scan_without_looping(tmp_path, monkeypatch):
    from haversack.archives import unpack as unpack_mod
    from haversack.jobs.queue import enqueue
    from haversack.jobs.worker import run_worker

    cfg, engine, session = _worker_env(tmp_path, {"a.zip": _zip_bytes({"one.stl": b"1" * 50})})
    real = unpack_mod.extract_archive

    def no_space(*a, **k):
        raise ArchiveTooLarge("not enough free space", retryable=True)

    try:
        monkeypatch.setattr(unpack_mod, "extract_archive", no_space)
        enqueue(session, "scan", {"root": "r"})
        run_worker(cfg, once=True)  # returns: a failed retryable archive does not re-queue itself forever
        arc = session.scalars(select(Location).where(Location.rel_path == "a.zip")).one()
        session.refresh(arc)
        assert arc.unpack_retryable and _members(session) == []
        assert _kinds(session).count("unpack") == 1
        monkeypatch.setattr(unpack_mod, "extract_archive", real)
        enqueue(session, "scan", {"root": "r"})  # unchanged rescan: the next trigger retries it
        run_worker(cfg, once=True)
        assert [m.member_path for m in _members(session)] == ["one.stl"]
    finally:
        session.close()
        engine.dispose()


def test_permanent_failure_not_retried_by_scan(tmp_path):
    from haversack.jobs.queue import enqueue
    from haversack.jobs.worker import run_worker

    cfg, engine, session = _worker_env(tmp_path, {"bad.zip": b"PK\x03\x04 junk"})
    try:
        enqueue(session, "scan", {"root": "r"})
        run_worker(cfg, once=True)
        assert _kinds(session).count("unpack") == 1
        enqueue(session, "scan", {"root": "r"})
        run_worker(cfg, once=True)
        assert _kinds(session).count("unpack") == 1
    finally:
        session.close()
        engine.dispose()


def test_failure_to_record_a_failure_does_not_stop_the_run(env, monkeypatch):
    from sqlalchemy.exc import OperationalError

    cfg, session, _src = env({"a.zip": b"PK\x03\x04 junk", "b.zip": _zip_bytes({"two.stl": b"2" * 50})})
    real_commit = session.commit
    state = {"armed": True}

    def commit():
        if state["armed"] and any(isinstance(o, Location) and o.unpack_error for o in session.dirty):
            state["armed"] = False
            raise OperationalError("COMMIT", None, Exception("database is locked"))
        real_commit()

    monkeypatch.setattr(session, "commit", commit)
    stats = unpack_pending(session, cfg)
    assert not state["armed"] and stats.failed == 1
    assert [m.rel_path for m in _members(session)] == ["b.zip"]


def test_four_digit_split_first_volume_does_not_loop(tmp_path):
    """A ".7z.0001" first volume is selected by unpack_pending exactly as by unpack_wanted, so
    `worker --once` visits it (recording an attempt) and terminates instead of looping hash <-> unpack."""
    import threading

    from haversack.db.models import Job
    from haversack.jobs.queue import enqueue
    from haversack.jobs.worker import run_worker

    src = make_tree(tmp_path / "src", {"set/a.7z.0001": b"7z" * 40, "set/a.7z.0002": b"zz" * 40})
    cfg = Config(
        data_dir=tmp_path / "data",
        roots=[RootConfig(name="r", path=src, kind="library", extensions={"0001", "0002"})],
        leftover_patterns=[], min_dup_size=0, min_free_bytes=0,
    )
    engine = init_db(cfg)
    session = session_factory(engine)()
    try:
        enqueue(session, "scan", {"root": "r"})
        t = threading.Thread(target=run_worker, args=(cfg,), kwargs={"once": True}, daemon=True)
        t.start()
        t.join(timeout=60)
        assert not t.is_alive(), "worker --once kept re-queueing unpack"
        session.expire_all()
        first = session.scalars(select(Location).where(Location.rel_path == "set/a.7z.0001")).one()
        assert first.unpack_attempted_at is not None  # visited: unpacked or its failure recorded
        assert [j.kind for j in session.scalars(select(Job).order_by(Job.id))].count("unpack") <= 2
    finally:
        session.close()
        engine.dispose()


# ---------------------------------------------------------------- junk members


def test_junk_members_are_never_indexed(env):
    cfg, session, _src = env({"a.zip": _zip_bytes({
        "__MACOSX/Ogre/._ogre.stl": b"j" * 20, "Ogre/._ogre.stl": b"k" * 20, "Ogre/ogre.stl": b"o" * 50,
        "Ogre/.DS_Store": b"d" * 10,
    })})
    stats = unpack_pending(session, cfg)
    assert [m.member_path for m in _members(session)] == ["Ogre/ogre.stl"]
    assert stats.members == 1


def test_existing_junk_members_retired_on_next_unpack(env):
    cfg, session, _src = env({"a.zip": _zip_bytes({"Ogre/ogre.stl": b"o" * 50})})
    unpack_pending(session, cfg)
    arc = session.scalars(select(Location).where(Location.member_path.is_(None))).one()
    old = Location(
        root_id=arc.root_id, rel_path=arc.rel_path, member_path="__MACOSX/Ogre/._ogre.stl",
        archive_location_id=arc.id, size=20, mtime_ns=0, ext="stl", kind="mesh", missing=False,
    )
    session.add(old)
    session.commit()
    unpack_pending(session, cfg)
    session.refresh(old)
    assert old.missing
    live = [m.member_path for m in _members(session) if not m.missing]
    assert live == ["Ogre/ogre.stl"]
