import csv
import io
import os
import zipfile

import pytest
from conftest import make_tree
from sqlalchemy import select

from haversack.config import Config, ConsolidateConfig, ConsolidateSource, RootConfig
from haversack.consolidate.copier import copy_plan
from haversack.consolidate.planner import build_plan
from haversack.consolidate.verifier import verify_plan, write_report
from haversack.consolidate.writer import TargetError
from haversack.db.engine import init_db, session_factory
from haversack.db.models import ConsolidationItem, ConsolidationPlan

KINDS = frozenset({"mesh", "slicer_project", "image"})


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "fdm"
    root.mkdir()
    (tmp_path / "target").mkdir()
    cfg = Config(
        data_dir=tmp_path / "data",
        roots=[RootConfig(name="fdm", path=root, kind="library")],
        leftover_patterns=[],
        consolidate=ConsolidateConfig(
            target=tmp_path / "target", sources=[ConsolidateSource("fdm", "S-3D Printing", KINDS)]
        ),
    )
    engine = init_db(cfg)
    with session_factory(engine)() as session:
        yield cfg, session, tmp_path
    engine.dispose()


def _zip_bytes(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def _copied(env, files, archives=False):
    cfg, session, tmp = env
    if archives:
        src = cfg.consolidate.sources[0]
        cfg.consolidate.sources[0] = ConsolidateSource(src.root, src.dest, KINDS | {"archive"}, True)
    make_tree(tmp / "fdm", files)
    pid = build_plan(session, cfg)
    session.get(ConsolidationPlan, pid).status = "approved"
    session.commit()
    copy_plan(session, cfg, pid)
    return pid


def _items(session, pid):
    session.expire_all()
    return {i.rel_path: i for i in session.scalars(select(ConsolidationItem).where(ConsolidationItem.plan_id == pid))}


def _snapshot(base):
    return {str(p.relative_to(base)): (p.read_bytes(), p.stat().st_mtime_ns) for p in base.rglob("*") if p.is_file()}


def _report(env, pid):
    cfg, session, _ = env
    md, _csv = write_report(session, cfg, pid)
    return md.read_text(encoding="utf-8")


def test_verify_marks_verified(env):
    cfg, session, _ = env
    pid = _copied(env, {"a.stl": 100, "sub/b.3mf": 200})
    stats = verify_plan(session, cfg, pid)
    assert stats.verified == 2 and stats.verify_failed == 0
    for it in _items(session, pid).values():
        assert it.status == "verified" and it.dst_hash == it.src_hash and it.verified_at is not None


def test_tampered_destination_fails(env):
    cfg, session, tmp = env
    pid = _copied(env, {"bad/a.stl": 100, "good/b.stl": 100})
    dst = tmp / "target" / "S-3D Printing" / "bad" / "a.stl"
    data = bytearray(dst.read_bytes())
    data[0] ^= 0xFF
    dst.write_bytes(bytes(data))
    stats = verify_plan(session, cfg, pid)
    items = _items(session, pid)
    assert stats.verify_failed == 1 and items["bad/a.stl"].status == "verify_failed"
    text = _report(env, pid)
    assert "bad: NOT safe" in text and "good: safe to remove from PC" in text
    assert "[verify_failed] fdm/bad/a.stl" in text


def test_missing_destination_fails(env):
    cfg, session, tmp = env
    pid = _copied(env, {"a.stl": 100})
    (tmp / "target" / "S-3D Printing" / "a.stl").unlink()
    assert verify_plan(session, cfg, pid).verify_failed == 1


def test_folder_with_excluded_zip_not_safe(env):
    cfg, session, _ = env
    files = {"dl/a.stl": 100, "dl/junk.zip": _zip_bytes({"readme.txt": b"hi"}), "ok/b.stl": 50}
    pid = _copied(env, files, archives=True)
    assert _items(session, pid)["dl/junk.zip"].status == "excluded"
    verify_plan(session, cfg, pid)
    text = _report(env, pid)
    assert "dl: NOT safe" in text
    assert "1 excluded and 0 review" in text
    assert "ok: safe to remove from PC" in text


def test_top_level_group_and_header(env):
    cfg, session, _ = env
    pid = _copied(env, {"a.stl": 100})
    verify_plan(session, cfg, pid)
    text = _report(env, pid)
    assert text.count("Haversack never deletes. Remove PC copies yourself, using only folders marked safe.") == 1
    assert "(top level): safe to remove from PC" in text


def test_source_changed_after_copy_flagged(env):
    cfg, session, tmp = env
    pid = _copied(env, {"dir/a.stl": 100, "dir/b.stl": 100, "other/c.stl": 100})
    os.utime(tmp / "fdm" / "dir" / "a.stl", (1_000_000_000, 1_000_000_000))
    stats = verify_plan(session, cfg, pid)
    assert stats.verified == 3 and stats.source_changed_after_copy == 1
    assert _items(session, pid)["dir/a.stl"].status == "verified"
    text = _report(env, pid)
    assert "dir: NOT safe" in text and "other: safe to remove from PC" in text
    assert "fdm/dir/a.stl (source changed)" in text


def test_source_missing_after_copy_not_safe(env):
    cfg, session, tmp = env
    pid = _copied(env, {"dir/a.stl": 100})
    (tmp / "fdm" / "dir" / "a.stl").unlink()
    verify_plan(session, cfg, pid)
    assert _items(session, pid)["dir/a.stl"].status == "verified"
    assert "dir: NOT safe" in _report(env, pid)


def test_unverified_items_block_safe(env):
    cfg, session, _ = env
    pid = _copied(env, {"dir/a.stl": 100})  # still `copied`, never verified
    assert "dir: NOT safe" in _report(env, pid)


def test_manifest_rows_match_verified(env):
    cfg, session, _ = env
    pid = _copied(env, {"a.stl": 100, "sub/b.stl": 100, "x.zip": b"PK"})
    verify_plan(session, cfg, pid)
    _md, csv_path = write_report(session, cfg, pid)
    with open(csv_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    verified = [i for i in _items(session, pid).values() if i.status == "verified"]
    assert len(rows) == len(verified) == 2
    assert {r["rel_path"]: r["blake2b"] for r in rows} == {i.rel_path: i.dst_hash for i in verified}
    assert list(rows[0]) == ["root", "rel_path", "size", "blake2b", "dest_rel", "status"]


def test_report_files_under_data_dir(env):
    cfg, session, _ = env
    pid = _copied(env, {"a.stl": 100})
    verify_plan(session, cfg, pid)
    md, csv_path = write_report(session, cfg, pid)
    for p in (md, csv_path):
        assert p.is_relative_to(cfg.data_dir / "consolidate") and p.exists()


def test_verify_leaves_sources_and_target_untouched(env):
    cfg, session, tmp = env
    pid = _copied(env, {"a.stl": 100, "sub/b.stl": 300})
    src, tgt = _snapshot(tmp / "fdm"), _snapshot(tmp / "target")
    verify_plan(session, cfg, pid)
    write_report(session, cfg, pid)
    assert _snapshot(tmp / "fdm") == src and _snapshot(tmp / "target") == tgt


def test_verify_is_resumable(env):
    cfg, session, _ = env
    pid = _copied(env, {"a.stl": 100, "b.stl": 100})
    assert verify_plan(session, cfg, pid).verified == 2
    again = verify_plan(session, cfg, pid)
    assert again.verified == 0 and again.verify_failed == 0


def test_target_unreachable_writes_nothing(env):
    cfg, session, tmp = env
    pid = _copied(env, {"a.stl": 100})
    (tmp / "target" / "S-3D Printing" / "a.stl").unlink()
    (tmp / "target" / "S-3D Printing").rmdir()
    (tmp / "target").rmdir()
    with pytest.raises(TargetError):
        verify_plan(session, cfg, pid)
    assert _items(session, pid)["a.stl"].status == "copied"
