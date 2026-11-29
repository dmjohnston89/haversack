import csv
import io
import os
import zipfile

import pytest
from conftest import make_dir_link, make_tree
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
    assert "(not its subfolders): safe to remove from PC" in text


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


def test_unplanned_kind_file_blocks_folder(env):
    cfg, session, tmp = env
    pid = _copied(env, {"dir/a.stl": 100, "dir/notes.pdf": 10, "dir/readme.txt": 5, "ok/b.stl": 50})
    verify_plan(session, cfg, pid)
    text = _report(env, pid)
    assert "dir: NOT safe" in text and "2 file(s) on disk" in text
    assert "ok: safe to remove from PC" in text
    assert "notes.pdf" not in text.replace("[", "")  # private names are not listed for unaccounted files
    assert "Source NOT safe as a whole: 1 of 2" in text


def test_file_added_after_plan_blocks_folder(env):
    cfg, session, tmp = env
    pid = _copied(env, {"dir/a.stl": 100})
    verify_plan(session, cfg, pid)
    make_tree(tmp / "fdm", {"dir/new.stl": 20})
    assert "dir: NOT safe" in _report(env, pid)


def test_walk_error_blocks_folder(env, monkeypatch):
    from haversack.consolidate import verifier

    cfg, session, _ = env
    pid = _copied(env, {"dir/a.stl": 100, "ok/b.stl": 50})
    verify_plan(session, cfg, pid)
    real = verifier.list_files

    def flaky(base, rel_dir, on_error, recursive=True, on_link=None):
        yield from real(base, rel_dir, on_error, recursive, on_link)
        if rel_dir == "dir":
            on_error("dir/locked", PermissionError("denied"))

    monkeypatch.setattr(verifier, "list_files", flaky)
    text = _report(env, pid)
    assert "dir: NOT safe" in text and "ok: safe to remove from PC" in text


def test_unreachable_root_at_report_time_not_safe(env):
    cfg, session, tmp = env
    pid = _copied(env, {"dir/a.stl": 100})
    verify_plan(session, cfg, pid)
    (tmp / "fdm").rename(tmp / "fdm-away")
    text = _report(env, pid)
    assert "dir: NOT safe" in text and "safe to remove from PC" not in text


def test_junk_file_ignored_and_whole_source_safe(env):
    cfg, session, _ = env
    pid = _copied(env, {"dir/a.stl": 100, "dir/Thumbs.db": 10})
    verify_plan(session, cfg, pid)
    text = _report(env, pid)
    assert "dir: safe to remove from PC" in text and "1 ignored OS junk" in text
    assert "Whole source safe to remove: all 1 items verified and nothing else on disk." in text


def test_top_level_unaccounted_file_blocks_group_and_source(env):
    cfg, session, _ = env
    pid = _copied(env, {"a.stl": 100, "readme.txt": 3, "dir/b.stl": 10})
    verify_plan(session, cfg, pid)
    text = _report(env, pid)
    assert "(not its subfolders): NOT safe" in text
    assert "Source NOT safe as a whole" in text


def test_plan_status_line_and_missing_src_hash(env):
    cfg, session, _ = env
    pid = _copied(env, {"a.stl": 100})
    it = _items(session, pid)["a.stl"]
    it.src_hash = None
    session.commit()
    verify_plan(session, cfg, pid)
    assert _items(session, pid)["a.stl"].error == "no source hash recorded"
    assert "Plan status: approved" in _report(env, pid)


@pytest.mark.parametrize("seg", ["#recycle", "#RECYCLE", "@eaDir", ".manyfold"])
def test_real_files_under_junk_folders_block_safe(env, seg):
    cfg, session, _ = env
    pid = _copied(env, {"Behir/a.stl": 100, f"Behir/{seg}/irreplaceable.stl": 50, "ok/b.stl": 10})
    verify_plan(session, cfg, pid)
    text = _report(env, pid)
    assert "Behir: NOT safe" in text and "ok: safe to remove from PC" in text
    assert "Whole source safe" not in text


def test_os_junk_files_still_ignored(env):
    cfg, session, _ = env
    pid = _copied(env, {"Behir/a.stl": 100, "Behir/Thumbs.db": 5, "Behir/__MACOSX/x": 5, "Behir/._a.stl": 5})
    verify_plan(session, cfg, pid)
    text = _report(env, pid)
    assert "Behir: safe to remove from PC" in text and "Whole source safe" in text


def test_symlink_in_group_blocks_safe(env):
    cfg, session, tmp = env
    pid = _copied(env, {"Behir/a.stl": 100, "ok/b.stl": 10})
    (tmp / "elsewhere").mkdir()
    (tmp / "elsewhere" / "secret.stl").write_bytes(b"s")
    make_dir_link(tmp / "fdm" / "Behir" / "lnk", tmp / "elsewhere")
    verify_plan(session, cfg, pid)
    text = _report(env, pid)
    assert "Behir: NOT safe" in text and "ok: safe to remove from PC" in text
    assert "Whole source safe" not in text


def test_target_lost_mid_verify_stops_and_resumes(env):
    cfg, session, tmp = env
    pid = _copied(env, {"a.stl": 100, "b.stl": 100, "c.stl": 100})
    away = tmp / "target_away"

    def cb(stats, n, total):
        if n == 1:
            (tmp / "target").rename(away)

    stats = verify_plan(session, cfg, pid, on_progress=cb)
    assert stats.stopped_target_lost and stats.verified == 1 and stats.verify_failed == 0
    got = sorted(i.status for i in _items(session, pid).values())
    assert got == ["copied", "copied", "verified"]
    away.rename(tmp / "target")
    stats = verify_plan(session, cfg, pid)
    assert not stats.stopped_target_lost and stats.verified == 2
    assert {i.status for i in _items(session, pid).values()} == {"verified"}


def test_verify_failed_is_retried(env):
    cfg, session, tmp = env
    pid = _copied(env, {"a.stl": 100})
    dst = tmp / "target" / "S-3D Printing" / "a.stl"
    good = dst.read_bytes()
    dst.write_bytes(b"bad")
    assert verify_plan(session, cfg, pid).verify_failed == 1
    dst.write_bytes(good)
    stats = verify_plan(session, cfg, pid)
    assert stats.verified == 1 and _items(session, pid)["a.stl"].status == "verified"


def test_verify_refuses_changed_target(env):
    cfg, session, tmp = env
    pid = _copied(env, {"a.stl": 100})
    (tmp / "other").mkdir()
    cfg.consolidate.target = tmp / "other"
    with pytest.raises(TargetError):
        verify_plan(session, cfg, pid)
    assert _items(session, pid)["a.stl"].status == "copied"


@pytest.mark.parametrize(
    "status, needle",
    [
        ("verify_failed", "delete it yourself, then re-plan"),
        ("source_changed", "re-plan to pick these up"),
        ("source_missing", "re-plan to pick these up"),
        ("conflict", "resolve it by hand"),
    ],
)
def test_report_recovery_guidance(env, status, needle):
    cfg, session, tmp = env
    pid = _copied(env, {"a.stl": 100})
    it = _items(session, pid)["a.stl"]
    it.status = status
    it.error = "hash mismatch" if status == "verify_failed" else "x"
    session.commit()
    text = _report(env, pid)
    assert needle in text
    if status == "verify_failed":
        assert "the copy at" in text and "is bad" in text
