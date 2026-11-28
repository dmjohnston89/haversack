import csv
import os
import sys
import zipfile

import pytest
from conftest import make_tree
from sqlalchemy import select

from haversack.config import Config, ConsolidateConfig, ConsolidateSource, RootConfig
from haversack.consolidate.planner import build_plan, summarize, write_plan_files
from haversack.db.engine import init_db, session_factory
from haversack.db.models import ConsolidationItem, ConsolidationPlan
from haversack.sources.readonly import RootUnavailable, fs_path

KINDS = frozenset({"mesh", "slicer_project", "image"})


def _make_config(tmp_path, fdm_kinds=KINDS, dl_kinds=frozenset({"mesh", "archive"}), check_archives=True):
    fdm = tmp_path / "fdm"
    dl = tmp_path / "downloads"
    fdm.mkdir(exist_ok=True)
    dl.mkdir(exist_ok=True)
    target = tmp_path / "target"
    target.mkdir(exist_ok=True)
    roots = [
        RootConfig(name="fdm", path=fdm, kind="library"),
        RootConfig(name="downloads", path=dl, kind="import", exclude=["Telegram Desktop/**"]),
    ]
    consolidate = ConsolidateConfig(
        target=target,
        sources=[
            ConsolidateSource("fdm", "S-3D Printing", frozenset(fdm_kinds)),
            ConsolidateSource("downloads", "Downloads", frozenset(dl_kinds), check_archives),
        ],
    )
    return Config(
        data_dir=tmp_path / "data", roots=roots, leftover_patterns=[], consolidate=consolidate
    )


@pytest.fixture
def env(tmp_path):
    cfg = _make_config(tmp_path)
    engine = init_db(cfg)
    with session_factory(engine)() as session:
        yield cfg, session, tmp_path
    engine.dispose()


def _items(session, plan_id):
    return {
        (i.root, i.rel_path): i
        for i in session.scalars(select(ConsolidationItem).where(ConsolidationItem.plan_id == plan_id))
    }


def _zip(path, members):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)


def test_plan_filters_by_kind(env):
    cfg, session, tmp = env
    make_tree(tmp / "fdm", {"a.stl": 10, "b.lys": 10, "c.jpg": 10, "d.mp4": 10, "e.pdf": 10})
    pid = build_plan(session, cfg)
    items = _items(session, pid)
    assert {k: i.status for k, i in items.items()} == {
        ("fdm", "a.stl"): "planned",
        ("fdm", "b.lys"): "planned",
        ("fdm", "c.jpg"): "planned",
    }
    s = summarize(session, pid)
    fdm = next(x for x in s.sources if x.root == "fdm")
    assert fdm.skipped == {"doc": 1}
    assert fdm.files == 3


def test_plan_respects_root_excludes_and_junk(env):
    cfg, session, tmp = env
    make_tree(tmp / "downloads", {"Telegram Desktop/x.stl": 5, "__MACOSX/._y.stl": 5, "ok.stl": 5})
    pid = build_plan(session, cfg)
    assert set(_items(session, pid)) == {("downloads", "ok.stl")}


def test_plan_dest_rel_layout(env):
    cfg, session, tmp = env
    make_tree(tmp / "fdm", {"D&D/Monsters/Behir/body.stl": 5})
    pid = build_plan(session, cfg)
    item = _items(session, pid)[("fdm", "D&D/Monsters/Behir/body.stl")]
    assert item.dest_rel == "S-3D Printing/D&D/Monsters/Behir/body.stl"
    assert item.kind == "mesh"


def test_zip_with_mesh_planned_without_mesh_excluded(env):
    cfg, session, tmp = env
    _zip(tmp / "downloads" / "models.zip", {"x.stl": b"abc"})
    _zip(tmp / "downloads" / "photos.zip", {"a.jpg": b"abc"})
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in (tmp / "downloads").glob("*.zip")}
    pid = build_plan(session, cfg)
    items = _items(session, pid)
    assert items[("downloads", "models.zip")].status == "planned"
    assert items[("downloads", "photos.zip")].status == "excluded"
    after = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in (tmp / "downloads").glob("*.zip")}
    assert before == after
    dl = next(x for x in summarize(session, pid).sources if x.root == "downloads")
    assert dl.excluded == 1 and dl.review == 0 and dl.files == 1


def test_7z_in_checked_source_is_review(env):
    cfg, session, tmp = env
    make_tree(tmp / "downloads", {"pack.7z": 50})
    pid = build_plan(session, cfg)
    assert _items(session, pid)[("downloads", "pack.7z")].status == "review"


def test_corrupt_zip_is_review(env):
    cfg, session, tmp = env
    make_tree(tmp / "downloads", {"bad.zip": 100, "ok.stl": 5})
    pid = build_plan(session, cfg)
    items = _items(session, pid)
    assert items[("downloads", "bad.zip")].status == "review"
    assert items[("downloads", "ok.stl")].status == "planned"


def test_dest_exists_counted(env):
    cfg, session, tmp = env
    make_tree(tmp / "fdm", {"a.stl": 5, "b.stl": 5})
    make_tree(tmp / "target" / "S-3D Printing", {"a.stl": 5})
    pid = build_plan(session, cfg)
    fdm = next(x for x in summarize(session, pid).sources if x.root == "fdm")
    assert fdm.dest_exists == 1


def test_new_plan_supersedes_draft(env):
    cfg, session, tmp = env
    make_tree(tmp / "fdm", {"a.stl": 5})
    first = build_plan(session, cfg)
    second = build_plan(session, cfg)
    plans = {p.id: p.status for p in session.scalars(select(ConsolidationPlan))}
    assert plans == {first: "superseded", second: "draft"}


def test_missing_root_aborts_without_plan(env):
    cfg, session, tmp = env
    make_tree(tmp / "fdm", {"a.stl": 5})
    (tmp / "downloads").rmdir()
    with pytest.raises(RootUnavailable):
        build_plan(session, cfg)
    assert session.scalars(select(ConsolidationPlan)).all() == []
    assert session.scalars(select(ConsolidationItem)).all() == []


def test_plan_files_written_under_data_dir(env):
    cfg, session, tmp = env
    make_tree(tmp / "fdm", {"a.stl": 5, "b.jpg": 5})
    make_tree(tmp / "downloads", {"pack.7z": 20})
    pid = build_plan(session, cfg)
    csv_path, md_path = write_plan_files(session, cfg, pid)
    assert csv_path.is_relative_to(cfg.data_dir) and md_path.is_relative_to(cfg.data_dir)
    with open(csv_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert list(rows[0]) == ["status", "root", "rel_path", "size", "kind", "dest_rel"]
    assert len(rows) == len(_items(session, pid)) == 3
    assert "S-3D Printing" in md_path.read_text(encoding="utf-8")


def _snapshot(base):
    snap = {}
    for dirpath, _dirs, files in os.walk(base):
        for name in files:
            p = os.path.join(dirpath, name)
            with open(p, "rb") as f:
                snap[p] = (f.read(), os.stat(p).st_mtime_ns)
    return snap


def test_plan_leaves_sources_untouched(env):
    cfg, session, tmp = env
    make_tree(tmp / "fdm", {"a.stl": 10, "sub/b.lys": 10})
    _zip(tmp / "downloads" / "m.zip", {"x.stl": b"abc"})
    make_tree(tmp / "downloads", {"pack.7z": 10})
    before = _snapshot(tmp / "fdm") | _snapshot(tmp / "downloads")
    pid = build_plan(session, cfg)
    write_plan_files(session, cfg, pid)
    after = _snapshot(tmp / "fdm") | _snapshot(tmp / "downloads")
    assert before == after


@pytest.mark.skipif(sys.platform != "win32", reason="extended-length paths are Windows-only")
def test_dest_exists_counted_for_long_destination_path(env):
    cfg, session, tmp = env
    rel = "/".join(["d" * 50] * 5) + "/a.stl"  # destination path well over 260 characters
    make_tree(tmp / "fdm", {rel: 5})
    long_dest = fs_path(tmp / "target" / "S-3D Printing" / rel)
    assert len(str(tmp / "target" / "S-3D Printing" / rel)) > 260
    os.makedirs(os.path.dirname(long_dest))
    with open(long_dest, "wb") as f:
        f.write(b"x")
    pid = build_plan(session, cfg)
    fdm = next(x for x in summarize(session, pid).sources if x.root == "fdm")
    assert fdm.dest_exists == 1


def test_failed_build_leaves_no_draft(env, monkeypatch):
    from haversack.consolidate import planner

    cfg, session, tmp = env
    make_tree(tmp / "fdm", {"a.stl": 5, "b.stl": 5})
    real = planner.iter_entries

    def boom(root, on_error):
        it = real(root, on_error)
        yield next(it)
        raise RuntimeError("killed mid-walk")

    monkeypatch.setattr(planner, "iter_entries", boom)
    with pytest.raises(RuntimeError, match="killed mid-walk"):
        build_plan(session, cfg)
    assert [p for p in session.scalars(select(ConsolidationPlan)) if p.status == "draft"] == []
