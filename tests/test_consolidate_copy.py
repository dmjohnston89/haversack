import os
import sys

import pytest
from conftest import make_dir_link, make_raw_file, make_tree
from sqlalchemy import select

from haversack.config import Config, ConsolidateConfig, ConsolidateSource, RootConfig
from haversack.consolidate import writer
from haversack.consolidate.copier import copy_plan
from haversack.consolidate.planner import build_plan
from haversack.consolidate.writer import ConflictError, TargetError, check_target, copy_file
from haversack.db.engine import init_db, session_factory
from haversack.db.models import ConsolidationItem, ConsolidationPlan
from haversack.scan.hashing import full_hash

EXT = "\\" * 2 + "?" + "\\"
KINDS = frozenset({"mesh", "slicer_project", "image"})


def _config(tmp_path):
    root = tmp_path / "fdm"
    root.mkdir(exist_ok=True)
    target = tmp_path / "target"
    target.mkdir(exist_ok=True)
    return Config(
        data_dir=tmp_path / "data",
        roots=[RootConfig(name="fdm", path=root, kind="library")],
        leftover_patterns=[],
        consolidate=ConsolidateConfig(target=target, sources=[ConsolidateSource("fdm", "S-3D Printing", KINDS)]),
    )


@pytest.fixture
def env(tmp_path):
    cfg = _config(tmp_path)
    engine = init_db(cfg)
    with session_factory(engine)() as session:
        yield cfg, session, tmp_path
    engine.dispose()


def _plan(env, files, approve=True, mtime=None):
    cfg, session, tmp = env
    make_tree(tmp / "fdm", files)
    if mtime is not None:
        for p in (tmp / "fdm").rglob("*"):
            if p.is_file():
                os.utime(p, (mtime, mtime))
    pid = build_plan(session, cfg)
    if approve:
        session.get(ConsolidationPlan, pid).status = "approved"
        session.commit()
    return pid


def _items(session, pid):
    return {i.rel_path: i for i in session.scalars(select(ConsolidationItem).where(ConsolidationItem.plan_id == pid))}


def _dest(tmp, rel):
    return tmp / "target" / "S-3D Printing" / rel


def _snapshot(base):
    return {
        str(p.relative_to(base)): (p.read_bytes(), p.stat().st_mtime_ns) for p in base.rglob("*") if p.is_file()
    }


def test_copy_refuses_unapproved_plan(env):
    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 10}, approve=False)
    with pytest.raises(PermissionError):
        copy_plan(session, cfg, pid)
    assert list((tmp / "target").iterdir()) == []


def test_copy_copies_and_hashes(env):
    cfg, session, tmp = env
    old = 1_600_000_000
    pid = _plan(env, {"a.stl": 100, "sub/b.3mf": 2000, "sub/deep/c.jpg": 5}, mtime=old)
    stats = copy_plan(session, cfg, pid)
    assert stats.copied == 3 and stats.bytes == 2105
    for rel, item in _items(session, pid).items():
        src, dst = tmp / "fdm" / rel, _dest(tmp, rel)
        assert item.status == "copied"
        assert dst.read_bytes() == src.read_bytes()
        assert item.src_hash == full_hash(src)
        assert item.copied_at is not None
        assert int(dst.stat().st_mtime) == old
    assert not list((tmp / "target").rglob("*.haversack-partial"))


def test_copy_leaves_sources_untouched(env):
    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 100, "sub/b.stl": 300})
    before = _snapshot(tmp / "fdm")
    copy_plan(session, cfg, pid)
    assert _snapshot(tmp / "fdm") == before


def test_existing_identical_dest_not_rewritten(env):
    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 100, "b.stl": 50})
    dst = _dest(tmp, "a.stl")
    dst.parent.mkdir(parents=True)
    dst.write_bytes((tmp / "fdm" / "a.stl").read_bytes())
    os.utime(dst, (1_500_000_000, 1_500_000_000))
    before = dst.stat()
    stats = copy_plan(session, cfg, pid)
    after = dst.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert stats.already_present == 1 and stats.copied == 1
    assert _items(session, pid)["a.stl"].status == "copied"


def test_existing_different_dest_is_conflict(env):
    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 100})
    dst = _dest(tmp, "a.stl")
    dst.parent.mkdir(parents=True)
    dst.write_bytes(b"someone else's bytes")
    stats = copy_plan(session, cfg, pid)
    assert dst.read_bytes() == b"someone else's bytes"
    assert stats.conflict == 1 and stats.copied == 0
    assert _items(session, pid)["a.stl"].status == "conflict"
    assert not list((tmp / "target").rglob("*.haversack-partial"))


def test_source_changed_after_plan_skipped(env):
    cfg, session, tmp = env
    pid = _plan(env, {"changed.stl": 100, "gone.stl": 100, "ok.stl": 100})
    (tmp / "fdm" / "changed.stl").write_bytes(b"x" * 150)
    (tmp / "fdm" / "gone.stl").unlink()
    stats = copy_plan(session, cfg, pid)
    items = _items(session, pid)
    assert items["changed.stl"].status == "source_changed"
    assert items["gone.stl"].status == "source_missing"
    assert items["ok.stl"].status == "copied"
    assert (stats.source_changed, stats.source_missing, stats.copied) == (1, 1, 1)
    assert not _dest(tmp, "changed.stl").exists() and not _dest(tmp, "gone.stl").exists()


def test_same_size_rewrite_is_source_changed(env):
    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 100})
    src = tmp / "fdm" / "a.stl"
    src.write_bytes(b"y" * 100)
    os.utime(src, ns=(src.stat().st_atime_ns, src.stat().st_mtime_ns + 5_000_000_000))
    copy_plan(session, cfg, pid)
    assert _items(session, pid)["a.stl"].status == "source_changed"
    assert not _dest(tmp, "a.stl").exists()


def test_interrupted_copy_leaves_no_final_file(env, monkeypatch):
    cfg, session, tmp = env
    pid = _plan(env, {"big.stl": 3 * 1024 * 1024})
    real = writer._write_chunk
    calls = {"n": 0}

    def flaky(fout, data):
        calls["n"] += 1
        if calls["n"] > 1:
            raise OSError("connection dropped")
        real(fout, data)

    monkeypatch.setattr(writer, "_write_chunk", flaky)
    stats = copy_plan(session, cfg, pid)
    assert calls["n"] == 2 and stats.failed == 1
    item = _items(session, pid)["big.stl"]
    assert item.status == "failed" and "connection dropped" in item.error
    assert not _dest(tmp, "big.stl").exists()
    assert not list((tmp / "target").rglob("*.haversack-partial"))

    monkeypatch.setattr(writer, "_write_chunk", real)
    stats = copy_plan(session, cfg, pid)
    assert stats.copied == 1
    item = _items(session, pid)["big.stl"]
    session.refresh(item)
    assert item.status == "copied" and item.error is None
    assert _dest(tmp, "big.stl").read_bytes() == (tmp / "fdm" / "big.stl").read_bytes()


def test_disk_full_stops_the_run(env, monkeypatch):
    import errno

    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 10, "b.stl": 10, "c.stl": 10})

    def full(fout, data):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(writer, "_write_chunk", full)
    stats = copy_plan(session, cfg, pid)
    statuses = {r: i.status for r, i in _items(session, pid).items()}
    assert stats.failed == 1
    assert statuses == {"a.stl": "failed", "b.stl": "planned", "c.stl": "planned"}


def test_stale_partial_removed_on_rerun(env):
    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 100})
    partial = _dest(tmp, "a.stl").with_name("a.stl.haversack-partial")
    partial.parent.mkdir(parents=True)
    partial.write_bytes(b"half a file")
    copy_plan(session, cfg, pid)
    assert not partial.exists()
    assert _dest(tmp, "a.stl").read_bytes() == (tmp / "fdm" / "a.stl").read_bytes()


def test_dest_rel_escape_rejected(tmp_path):
    src = tmp_path / "a.stl"
    src.write_bytes(b"abc")
    target = tmp_path / "target"
    target.mkdir()
    for bad in ("../x.stl", "C:/x.stl", "/x.stl", "a/../../x.stl", "\\x.stl", "a/b:stream"):
        with pytest.raises(ValueError):
            copy_file(src, target, bad)
    assert not (tmp_path / "x.stl").exists()
    assert list(target.iterdir()) == []


def test_copy_file_conflict_and_identical(tmp_path):
    src = tmp_path / "a.stl"
    src.write_bytes(b"abc")
    target = tmp_path / "target"
    target.mkdir()
    digest, created = copy_file(src, target, "d/a.stl")
    assert created and digest == full_hash(src)
    assert copy_file(src, target, "d/a.stl") == (digest, False)
    (target / "d" / "a.stl").write_bytes(b"other")
    with pytest.raises(ConflictError):
        copy_file(src, target, "d/a.stl")
    assert (target / "d" / "a.stl").read_bytes() == b"other"


def test_check_target_missing(tmp_path):
    cfg = _config(tmp_path)
    cfg.consolidate.target = tmp_path / "nope"
    with pytest.raises(TargetError):
        check_target(cfg)


def test_check_target_ok(tmp_path):
    cfg = _config(tmp_path)
    assert check_target(cfg) == cfg.consolidate.target


def test_check_target_inside_root(tmp_path):
    cfg = _config(tmp_path)
    sub = cfg.roots[0].path / "sub"
    sub.mkdir()
    cfg.consolidate.target = sub
    with pytest.raises(TargetError):
        check_target(cfg)
    cfg.consolidate.target = cfg.roots[0].path
    with pytest.raises(TargetError):
        check_target(cfg)


def test_check_target_same_share_alias(tmp_path, monkeypatch):
    cfg = _config(tmp_path)
    target = os.path.realpath(cfg.consolidate.target)
    root = os.path.realpath(cfg.roots[0].path)

    def fake(path):
        path = str(path)
        if path == target:
            return "\\\\nas\\lib\\Consolidated"
        if path == root:
            return "\\\\nas\\lib"
        return path

    monkeypatch.setattr(writer, "resolve_unc", fake)
    with pytest.raises(TargetError, match="same share"):
        check_target(cfg)


def test_resolve_unc_unmapped_unchanged(tmp_path):
    assert writer.resolve_unc(str(tmp_path)) == str(tmp_path)
    assert writer.resolve_unc("relative/path") == "relative/path"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows long paths")
def test_long_destination_path(env):
    cfg, session, tmp = env
    root = tmp / "fdm"
    total = 250 - len(str(root)) - 1  # characters of rel_path
    n_dirs = (total - 20) // 61
    rel_dirs = [chr(97 + i) * 60 for i in range(n_dirs)]
    fname = "f" * (total - 61 * n_dirs - 4) + ".stl"
    rel = "/".join([*rel_dirs, fname])
    src = root.joinpath(*rel_dirs, fname)
    assert len(str(src)) == 250
    cur = root
    for d in rel_dirs:
        cur = cur / d
        os.mkdir(EXT + str(cur) if len(str(cur)) >= 240 else cur)
    with open(EXT + str(src), "wb") as f:
        f.write(b"long path content")
    pid = build_plan(session, cfg)
    session.get(ConsolidationPlan, pid).status = "approved"
    session.commit()
    dest = cfg.consolidate.target / "S-3D Printing" / rel
    assert len(str(dest)) > 260
    stats = copy_plan(session, cfg, pid)
    assert stats.copied == 1
    with open(EXT + str(dest), "rb") as f:
        assert f.read() == b"long path content"


def test_awkward_names_copied_identically(env):
    cfg, session, tmp = env
    names = ["Bone+Pile+-+Skeleton#121/Ø_skull (2).stl", "Ünïcødé/模型.3mf"]
    pid = _plan(env, {n: 7 for n in names})
    copy_plan(session, cfg, pid)
    for n in names:
        assert _dest(tmp, n).read_bytes() == (tmp / "fdm" / n).read_bytes()


def test_limit_copies_n_items(env):
    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 10, "b.stl": 10, "c.stl": 10, "d.stl": 10})
    stats = copy_plan(session, cfg, pid, limit=2)
    assert stats.copied == 2
    statuses = sorted(i.status for i in _items(session, pid).values())
    assert statuses == ["copied", "copied", "planned", "planned"]
    assert copy_plan(session, cfg, pid).copied == 2


def test_progress_callback(env):
    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 10, "b.stl": 10})
    seen = []
    copy_plan(session, cfg, pid, on_progress=lambda stats, n, total: seen.append((n, total)))
    assert seen == [(1, 2), (2, 2)]


def test_dest_appearing_mid_copy_is_never_overwritten(env, monkeypatch):
    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 100})
    dst = _dest(tmp, "a.stl")
    real = writer._write_chunk

    def racing(fout, data):
        dst.write_bytes(b"created by someone else")
        real(fout, data)

    monkeypatch.setattr(writer, "_write_chunk", racing)
    stats = copy_plan(session, cfg, pid)
    assert stats.conflict == 1 and stats.copied == 0
    assert dst.read_bytes() == b"created by someone else"
    assert not list((tmp / "target").rglob("*.haversack-partial"))
    assert _items(session, pid)["a.stl"].status == "conflict"


def test_source_modified_while_streaming_is_source_changed(env, monkeypatch):
    cfg, session, tmp = env
    pid = _plan(env, {"big.stl": 3 * 1024 * 1024})
    real = writer._write_chunk
    calls = {"n": 0}

    def tamper(fout, data):
        calls["n"] += 1
        if calls["n"] == 1:
            (tmp / "fdm" / "big.stl").write_bytes(b"z" * 3 * 1024 * 1024)
        real(fout, data)

    monkeypatch.setattr(writer, "_write_chunk", tamper)
    stats = copy_plan(session, cfg, pid)
    assert stats.source_changed == 1 and stats.copied == 0
    assert _items(session, pid)["big.stl"].status == "source_changed"
    assert not _dest(tmp, "big.stl").exists()
    assert not list((tmp / "target").rglob("*.haversack-partial"))


def test_copy_file_expect_mismatch_before_streaming(tmp_path):
    src = tmp_path / "a.stl"
    src.write_bytes(b"abc")
    target = tmp_path / "target"
    target.mkdir()
    with pytest.raises(writer.SourceChangedError):
        copy_file(src, target, "a.stl", expect=(4, src.stat().st_mtime_ns))
    assert list(target.iterdir()) == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows API")
def test_resolve_unc_accepts_disconnected_mapping(monkeypatch):
    import ctypes

    class Mpr:
        @staticmethod
        def WNetGetConnectionW(drive, buf, size):
            buf.value = "\\\\nas\\lib"
            return 1201

    class Fake:
        mpr = Mpr()

    monkeypatch.setattr(ctypes, "windll", Fake(), raising=False)
    assert writer.resolve_unc("H:\\Consolidated") == "\\\\nas\\lib\\Consolidated"


def test_check_target_parent_of_root(tmp_path, monkeypatch):
    cfg = _config(tmp_path)
    cfg.consolidate.target = tmp_path  # contains the root folder fdm
    with pytest.raises(TargetError, match="inside the target"):
        check_target(cfg)


def test_check_target_parent_of_root_on_same_share(tmp_path, monkeypatch):
    cfg = _config(tmp_path)
    target = os.path.realpath(cfg.consolidate.target)
    root = os.path.realpath(cfg.roots[0].path)
    mapping = {target: "\\\\nas\\lib", root: "\\\\nas\\lib\\3D Printing"}
    monkeypatch.setattr(writer, "resolve_unc", lambda p: mapping.get(str(p), str(p)))
    with pytest.raises(TargetError, match="inside the target"):
        check_target(cfg)


def test_unavailable_root_is_retryable_not_source_missing(env):
    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 10, "b.stl": 10})
    (tmp / "fdm").rename(tmp / "fdm_away")
    stats = copy_plan(session, cfg, pid)
    assert stats.source_missing == 0 and stats.failed == 2 and stats.roots_unavailable == ["fdm"]
    assert {i.status for i in _items(session, pid).values()} == {"failed"}
    (tmp / "fdm_away").rename(tmp / "fdm")
    assert copy_plan(session, cfg, pid).copied == 2


def test_run_stops_when_target_disappears(env, monkeypatch):
    from haversack.consolidate import copier

    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 10, "b.stl": 10, "c.stl": 10})

    def vanish(src, target, dest_rel, expect=None):
        os.rename(target, tmp / "target_gone")
        raise OSError("network name no longer available")

    monkeypatch.setattr(copier, "copy_file", vanish)
    stats = copy_plan(session, cfg, pid)
    assert stats.failed == 1
    assert sorted(i.status for i in _items(session, pid).values()) == ["failed", "planned", "planned"]


def test_keyboard_interrupt_propagates_and_keeps_earlier_results(env, monkeypatch):
    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 10, "b.stl": 10})
    real = writer._write_chunk
    calls = {"n": 0}

    def interrupt(fout, data):
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt
        real(fout, data)

    monkeypatch.setattr(writer, "_write_chunk", interrupt)
    with pytest.raises(KeyboardInterrupt):
        copy_plan(session, cfg, pid)
    session.expire_all()
    assert {r: i.status for r, i in _items(session, pid).items()} == {"a.stl": "copied", "b.stl": "planned"}
    assert not _dest(tmp, "b.stl").exists()
    assert not list((tmp / "target").rglob("*.haversack-partial"))


def test_copy_refuses_changed_target(env):
    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 100})
    (tmp / "other").mkdir()
    cfg.consolidate.target = tmp / "other"
    with pytest.raises(TargetError):
        copy_plan(session, cfg, pid)
    assert not any((tmp / "other").iterdir()) and not any((tmp / "target").iterdir())


def test_copy_refuses_changed_root(env):
    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 100})
    make_tree(tmp / "fdm2", {"a.stl": 100})
    cfg.roots[0].path = tmp / "fdm2"
    with pytest.raises(TargetError):
        copy_plan(session, cfg, pid)
    assert not any((tmp / "target").iterdir())


@pytest.mark.skipif(sys.platform != "win32", reason="case-insensitive paths")
def test_copy_accepts_case_change_of_paths(env):
    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 100})
    cfg.consolidate.target = type(tmp)(str(cfg.consolidate.target).upper())
    assert copy_plan(session, cfg, pid).copied == 1


def test_copy_stats_stopped_on_target_loss(env, monkeypatch):
    from haversack.consolidate import copier

    cfg, session, tmp = env
    pid = _plan(env, {"a.stl": 100, "b.stl": 100})

    def lose(*a, **kw):
        (tmp / "target").rename(tmp / "gone")
        raise OSError(5, "gone")

    monkeypatch.setattr(copier, "copy_file", lose)
    stats = copy_plan(session, cfg, pid)
    assert stats.stopped == "target lost" and stats.failed == 1


def test_copy_refuses_link_inside_target(env):
    cfg, session, tmp = env
    pid = _plan(env, {"sub/a.stl": 100})
    (tmp / "outside").mkdir()
    make_dir_link(tmp / "target" / "S-3D Printing", tmp / "outside")
    with pytest.raises(TargetError):
        copy_plan(session, cfg, pid)
    assert list((tmp / "outside").rglob("*")) == []


def test_copy_file_refuses_link_below_target(env):
    cfg, session, tmp = env
    make_tree(tmp / "fdm", {"a.stl": 10})
    (tmp / "outside").mkdir()
    (tmp / "target" / "d").mkdir()
    make_dir_link(tmp / "target" / "d" / "lnk", tmp / "outside")
    with pytest.raises(TargetError):
        copy_file(tmp / "fdm" / "a.stl", tmp / "target", "d/lnk/new/a.stl")
    assert list((tmp / "outside").rglob("*")) == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows name rules")
def test_trailing_dot_and_space_names_copy_identically(env):
    from haversack.consolidate.verifier import verify_plan

    cfg, session, tmp = env
    make_raw_file(tmp / "fdm" / "dir " / "a.stl", b"one")
    make_raw_file(tmp / "fdm" / "dir." / "b.stl", b"two")
    pid = build_plan(session, cfg)
    session.get(ConsolidationPlan, pid).status = "approved"
    session.commit()
    stats = copy_plan(session, cfg, pid)
    assert stats.copied == 2 and stats.failed == 0, stats
    assert sorted(os.listdir(str(tmp / "target" / "S-3D Printing"))) == ["dir ", "dir."]
    assert verify_plan(session, cfg, pid).verified == 2


@pytest.mark.skipif(sys.platform != "win32", reason="Windows name rules")
def test_copy_file_trailing_dot_file_name(env):
    cfg, session, tmp = env
    make_raw_file(tmp / "fdm" / "name.", b"data")
    digest, created = copy_file(tmp / "fdm" / "name.", tmp / "target", "S-3D Printing/name.")
    assert created and os.listdir(str(tmp / "target" / "S-3D Printing")) == ["name."]
