import io
from functools import partial

import pytest

from haversack.config import Config
from haversack.db.engine import init_db, session_factory
from haversack.db.models import File, Location, SourceRoot
from haversack.dupes import report

# These tests use tiny sizes; the min_dup_size floor has its own tests below.
duplicate_groups = partial(report.duplicate_groups, min_dup_size=0)
export_csv = partial(report.export_csv, min_dup_size=0)
folder_pairs = partial(report.folder_pairs, min_dup_size=0)
summary = partial(report.summary, min_dup_size=0)


@pytest.fixture
def session(tmp_path):
    engine = init_db(Config(data_dir=tmp_path / "data", roots=[], leftover_patterns=[]))
    with session_factory(engine)() as s:
        yield s


class Builder:
    def __init__(self, session):
        self.s = session
        self.roots = {}
        self.n = 0

    def root(self, name):
        if name not in self.roots:
            r = SourceRoot(name=name, path=f"/{name}", kind="library", priority=50)
            self.s.add(r)
            self.s.flush()
            self.roots[name] = r
        return self.roots[name]

    def file(self, size=10, kind="mesh"):
        self.n += 1
        f = File(hash=f"h{self.n}", size=size, ext="stl", kind=kind)
        self.s.add(f)
        self.s.flush()
        return f

    def loc(self, root, rel, file=None, *, size=10, leftover=False, priority=50, missing=False, quick_fp=None, member=None):
        lo = Location(
            root_id=self.root(root).id, rel_path=rel, member_path=member, size=size, mtime_ns=1, ext="stl",
            kind="mesh", quick_fp=quick_fp, file_id=file.id if file else None, is_leftover=leftover,
            priority=priority, missing=missing,
        )
        self.s.add(lo)
        self.s.flush()
        return lo


@pytest.fixture
def b(session):
    return Builder(session)


def test_group_and_waste(b, session):
    f = b.file(10)
    for i in range(3):
        b.loc("nas", f"d{i}/a.stl", f)
    total, groups = duplicate_groups(session)
    assert total == 1
    assert groups[0].wasted_bytes == 20
    assert len(groups[0].locations) == 3


def test_missing_excluded(b, session):
    f = b.file()
    b.loc("nas", "a.stl", f)
    b.loc("nas", "b.stl", f, missing=True)
    assert duplicate_groups(session) == (0, [])


def test_primary_prefers_non_leftover_then_priority(b, session):
    f = b.file()
    b.loc("nas", "_cleanup/a.stl", f, leftover=True)
    b.loc("nas", "Lib/a.stl", f)
    fdm = b.loc("fdm", "Favorites/a.stl", f, priority=100)
    _, (g,) = duplicate_groups(session)
    assert [lo.location_id for lo in g.locations if lo.is_primary] == [fdm.id]
    fdm.missing = True
    session.flush()
    _, (g,) = duplicate_groups(session)
    assert [lo.rel_path for lo in g.locations if lo.is_primary] == ["Lib/a.stl"]
    # an all-leftover group still has exactly one primary
    session.query(Location).filter(Location.rel_path == "Lib/a.stl").update({"is_leftover": True})
    _, (g,) = duplicate_groups(session)
    assert sum(lo.is_primary for lo in g.locations) == 1


def test_filters_and_paging(b, session):
    big = b.file(100)
    mid = b.file(50)
    small = b.file(5, kind="image")
    for f, root in ((big, "nas"), (mid, "nas"), (small, "fdm")):
        b.loc(root, f"x/{f.id}", f)
        b.loc(root, f"y/{f.id}", f)
    b.loc("fdm", "z/big", big)
    _, gs = duplicate_groups(session)
    assert [g.file_id for g in gs] == [big.id, mid.id, small.id]
    assert duplicate_groups(session, min_size=50)[0] == 2
    assert duplicate_groups(session, kind="image")[1][0].file_id == small.id
    total, gs = duplicate_groups(session, root="fdm")
    assert total == 2 and {g.file_id for g in gs} == {big.id, small.id}
    total, gs = duplicate_groups(session, limit=1, offset=1)
    assert total == 3 and [g.file_id for g in gs] == [mid.id]
    _, gs = duplicate_groups(session, sort="count")
    assert gs[0].file_id == big.id
    assert duplicate_groups(session, folder_pair=("nas:x", "fdm:z"))[0] == 1
    assert duplicate_groups(session, folder_pair=("nas:x", "nas:x"))[0] == 0
    assert duplicate_groups(session, folder_pair=("nas:x", "nas:y"))[0] == 2


def test_folder_pairs(b, session):
    for _ in range(2):
        f = b.file()
        b.loc("nas", f"_cleanup/{f.id}.stl", f)
        b.loc("nas", f"Rot Toad/{f.id}.stl", f)
    g = b.file()
    b.loc("nas", "top.stl", g)
    b.loc("nas", "Rot Toad/t.stl", g)
    pairs = folder_pairs(session)
    assert pairs[0] == ("nas:Rot Toad", "nas:_cleanup", 2, 20)
    assert ("nas:", "nas:Rot Toad", 1, 10) in pairs
    assert len(folder_pairs(session, limit=1)) == 1


def test_summary_combo_and_leftover(b, session):
    f1 = b.file(10)
    b.loc("nas", "a.stl", f1)
    b.loc("fdm", "a.stl", f1)
    b.loc("nas", "_cleanup/a.stl", f1, leftover=True)
    f2 = b.file(7)
    b.loc("nas", "b.stl", f2)
    b.loc("nas", "c.stl", f2)
    f3 = b.file(4)
    b.loc("nas", "_cleanup/d", f3, leftover=True)
    b.loc("nas", "_cleanup/e", f3, leftover=True)
    b.loc("nas", "u1", None, size=9, quick_fp="q")
    b.loc("nas", "u2", None, size=9, quick_fp="q")
    b.loc("nas", "u3", None, size=9, quick_fp="other")
    s = summary(session)
    assert (s.groups, s.files, s.extra_copies) == (3, 7, 4)
    assert s.wasted_bytes == 20 + 7 + 4
    assert s.by_root_combo == {"fdm+nas": (1, 20), "nas": (2, 11)}
    assert s.leftover_only_extra_copies == 2  # f1's leftover copy, f3's second copy
    assert s.unhashed_candidates == 2


def test_export_csv_roundtrip(b, session):
    for _ in range(3):
        f = b.file()
        b.loc("nas", f"a/{f.id}", f)
        b.loc("fdm", f"b/{f.id}", f)
    out = io.StringIO()
    assert export_csv(session, out) == 6
    lines = out.getvalue().splitlines()
    assert lines[0] == "hash,size,ext,root,rel_path,is_primary,is_leftover"
    assert len(lines) == 7


def test_tiny_files_never_group_by_default(b, session):
    lic = b.file(1024, kind="doc")
    for i in range(300):
        b.loc("nas", f"pack{i}/license.txt", lic, size=1024)
    for i in range(2):
        b.loc("nas", f"u{i}/readme.txt", None, size=1024, quick_fp="q")
    big = b.file(4096)
    b.loc("nas", "a/big.stl", big, size=4096)
    b.loc("fdm", "b/big.stl", big, size=4096)
    total, groups = report.duplicate_groups(session)
    assert total == 1 and groups[0].file_id == big.id
    s = report.summary(session)
    assert (s.groups, s.wasted_bytes, s.unhashed_candidates) == (1, 4096, 0)
    assert report.folder_pairs(session) == [("fdm:b", "nas:a", 1, 4096)]
    out = io.StringIO()
    assert report.export_csv(session, out) == 2


def test_disabled_root_not_counted(b, session):
    f = b.file()
    b.loc("nas", "a.stl", f)
    b.loc("nas", "b.stl", f)
    b.loc("old", "a.stl", f)
    g = b.file()
    b.loc("nas", "c.stl", g)
    b.loc("old", "c.stl", g)
    b.loc("old", "u1", None, size=9, quick_fp="q")
    b.loc("old", "u2", None, size=9, quick_fp="q")
    b.root("old").enabled = False
    session.flush()
    total, (grp,) = duplicate_groups(session)
    assert total == 1 and grp.file_id == f.id
    assert {lo.root for lo in grp.locations} == {"nas"}
    s = summary(session)
    assert (s.groups, s.files, s.wasted_bytes, s.unhashed_candidates) == (1, 2, 10, 0)
    assert s.by_root_combo == {"nas": (1, 10)}
    assert folder_pairs(session) == []  # both live copies sit in the same folder
    out = io.StringIO()
    assert export_csv(session, out) == 2
