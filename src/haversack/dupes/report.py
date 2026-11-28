"""Read-only exact-duplicate report over the indexed database.

A duplicate group is a File of at least `min_dup_size` bytes with two or more non-missing
Locations on enabled roots. Grouping,
filtering, sorting and paging happen in SQL; Locations are loaded only for the
page being returned.
"""

import csv
from dataclasses import dataclass, field
from itertools import combinations
from typing import Literal, TextIO

from sqlalchemy import Select, and_, case, func, literal, select
from sqlalchemy.orm import Session

from haversack.config import DEFAULT_MIN_DUP_SIZE
from haversack.db.models import File, Location, SourceRoot

_CSV_CHUNK = 500


@dataclass
class DupLocation:
    location_id: int
    root: str
    rel_path: str
    is_leftover: bool
    is_primary: bool
    priority: int


@dataclass
class DupGroup:
    file_id: int
    hash: str
    size: int
    ext: str
    kind: str
    locations: list[DupLocation] = field(default_factory=list)
    wasted_bytes: int = 0


@dataclass
class DupSummary:
    groups: int
    files: int
    extra_copies: int
    wasted_bytes: int
    by_root_combo: dict[str, tuple[int, int]]
    leftover_only_extra_copies: int
    unhashed_candidates: int


def _folder_key():
    """`<root name>:<first path segment>`, or `<root name>:` for files directly in the root."""
    slash = func.instr(Location.rel_path, "/")
    return case(
        (slash > 0, SourceRoot.name + literal(":") + func.substr(Location.rel_path, 1, slash - 1)),
        else_=SourceRoot.name + literal(":"),
    )


def _live_locations() -> Select:
    """Non-missing, hashed Locations on enabled roots, joined to their File and root."""
    return (
        select(Location.file_id)
        .join(File, File.id == Location.file_id)
        .join(SourceRoot, _live_root_join())
        .where(Location.missing.is_(False), Location.file_id.is_not(None))
    )


def _live_root_join():
    """Join a Location to its root, keeping only enabled roots (removed roots are disabled)."""
    return and_(SourceRoot.id == Location.root_id, SourceRoot.enabled.is_(True))


def _groups_select(
    *, root=None, folder_pair=None, min_size=0, kind=None, min_dup_size=DEFAULT_MIN_DUP_SIZE
) -> Select:
    count = func.count(Location.id)
    stmt = _live_locations().add_columns(File.size, count.label("cnt")).group_by(Location.file_id, File.size)
    floor = max(min_size, min_dup_size)
    if floor:
        stmt = stmt.where(File.size >= floor)
    if kind is not None:
        stmt = stmt.where(File.kind == kind)
    having = [count >= 2]
    if root is not None:
        having.append(func.sum(case((SourceRoot.name == root, 1), else_=0)) >= 1)
    if folder_pair is not None:
        a, b = folder_pair
        key = _folder_key()
        if a == b:
            having.append(func.sum(case((key == a, 1), else_=0)) >= 2)
        else:
            having.append(func.sum(case((key == a, 1), else_=0)) >= 1)
            having.append(func.sum(case((key == b, 1), else_=0)) >= 1)
    return stmt.having(and_(*having))


def _choose_primary(locs: list[DupLocation]) -> None:
    best = min(locs, key=lambda lo: (lo.is_leftover, -lo.priority, len(lo.rel_path), lo.location_id))
    best.is_primary = True


def duplicate_groups(
    session: Session,
    *,
    root: str | None = None,
    folder_pair: tuple[str, str] | None = None,
    min_size: int = 0,
    kind: str | None = None,
    sort: Literal["wasted", "size", "count"] = "wasted",
    offset: int = 0,
    limit: int = 100,
    min_dup_size: int = DEFAULT_MIN_DUP_SIZE,
) -> tuple[int, list[DupGroup]]:
    sub = _groups_select(
        root=root, folder_pair=folder_pair, min_size=min_size, kind=kind, min_dup_size=min_dup_size
    ).subquery()
    total = session.execute(select(func.count()).select_from(sub)).scalar_one()

    order = {
        "wasted": (sub.c.size * (sub.c.cnt - 1)).desc(),
        "size": sub.c.size.desc(),
        "count": sub.c.cnt.desc(),
    }[sort]
    page_ids = [
        r[0]
        for r in session.execute(select(sub.c.file_id).order_by(order, sub.c.file_id).offset(offset).limit(limit))
    ]
    if not page_ids:
        return total, []

    groups = {
        f.id: DupGroup(file_id=f.id, hash=f.hash, size=f.size, ext=f.ext, kind=f.kind)
        for f in session.scalars(select(File).where(File.id.in_(page_ids)))
    }
    rows = session.execute(
        select(Location.id, Location.file_id, SourceRoot.name, Location.rel_path, Location.is_leftover, Location.priority)
        .join(SourceRoot, _live_root_join())
        .where(Location.file_id.in_(page_ids), Location.missing.is_(False))
        .order_by(Location.id)
    )
    for lid, fid, rname, rel, leftover, prio in rows:
        groups[fid].locations.append(DupLocation(lid, rname, rel, bool(leftover), False, prio))
    result = []
    for fid in page_ids:
        g = groups[fid]
        _choose_primary(g.locations)
        g.wasted_bytes = g.size * (len(g.locations) - 1)
        result.append(g)
    return total, result


def summary(session: Session, min_dup_size: int = DEFAULT_MIN_DUP_SIZE) -> DupSummary:
    lc = func.sum(case((Location.is_leftover.is_(True), 1), else_=0))
    per_group = (
        _live_locations()
        .add_columns(File.size, func.count(Location.id).label("cnt"), lc.label("lc"))
        .where(File.size >= min_dup_size)
        .group_by(Location.file_id, File.size)
        .having(func.count(Location.id) >= 2)
        .subquery()
    )
    groups, files, wasted, leftovers, all_leftover = session.execute(
        select(
            func.count(),
            func.coalesce(func.sum(per_group.c.cnt), 0),
            func.coalesce(func.sum(per_group.c.size * (per_group.c.cnt - 1)), 0),
            func.coalesce(func.sum(per_group.c.lc), 0),
            func.coalesce(func.sum(case((per_group.c.lc == per_group.c.cnt, 1), else_=0)), 0),
        ).select_from(per_group)
    ).one()

    # Distinct (file, root) pairs of duplicate groups, in one pass.
    root_rows = session.execute(
        select(per_group.c.file_id, per_group.c.size, per_group.c.cnt, SourceRoot.name)
        .select_from(per_group)
        .join(Location, and_(Location.file_id == per_group.c.file_id, Location.missing.is_(False)))
        .join(SourceRoot, _live_root_join())
        .distinct()
    )
    roots_by_file: dict[int, tuple[int, set[str]]] = {}
    for fid, size, cnt, name in root_rows:
        roots_by_file.setdefault(fid, (size * (cnt - 1), set()))[1].add(name)
    combos: dict[str, tuple[int, int]] = {}
    for waste, names in roots_by_file.values():
        k = "+".join(sorted(names))
        g, w = combos.get(k, (0, 0))
        combos[k] = (g + 1, w + waste)

    cand = (
        select(func.count(Location.id).label("n"))
        .join(SourceRoot, _live_root_join())
        .where(
            Location.missing.is_(False),
            Location.member_path.is_(None),
            Location.size > 0,
            Location.size >= min_dup_size,
            Location.file_id.is_(None),
            Location.quick_fp.is_not(None),
        )
        .group_by(Location.size, Location.quick_fp)
        .having(func.count(Location.id) >= 2)
        .subquery()
    )
    unhashed = session.execute(select(func.coalesce(func.sum(cand.c.n), 0))).scalar_one()

    return DupSummary(
        groups=groups,
        files=files,
        extra_copies=files - groups,
        wasted_bytes=wasted,
        by_root_combo=combos,
        leftover_only_extra_copies=leftovers - all_leftover,
        unhashed_candidates=unhashed,
    )


def folder_pairs(
    session: Session, limit: int = 50, min_dup_size: int = DEFAULT_MIN_DUP_SIZE
) -> list[tuple[str, str, int, int]]:
    per_group = _groups_select(min_dup_size=min_dup_size).subquery()
    rows = session.execute(
        select(per_group.c.file_id, per_group.c.size, per_group.c.cnt, _folder_key())
        .select_from(per_group)
        .join(Location, and_(Location.file_id == per_group.c.file_id, Location.missing.is_(False)))
        .join(SourceRoot, _live_root_join())
        .distinct()
    )
    keys_by_file: dict[int, tuple[int, set[str]]] = {}
    for fid, size, cnt, key in rows:
        keys_by_file.setdefault(fid, (size * (cnt - 1), set()))[1].add(key)
    pairs: dict[tuple[str, str], tuple[int, int]] = {}
    for waste, keys in keys_by_file.values():
        for a, b in combinations(sorted(keys), 2):
            g, w = pairs.get((a, b), (0, 0))
            pairs[(a, b)] = (g + 1, w + waste)
    ranked = sorted(((a, b, g, w) for (a, b), (g, w) in pairs.items()), key=lambda t: (-t[2], -t[3], t[0], t[1]))
    return ranked[:limit]


def export_csv(session: Session, out: TextIO, min_dup_size: int = DEFAULT_MIN_DUP_SIZE) -> int:
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["hash", "size", "ext", "root", "rel_path", "is_primary", "is_leftover"])
    rows = 0
    offset = 0
    while True:
        total, page = duplicate_groups(session, offset=offset, limit=_CSV_CHUNK, min_dup_size=min_dup_size)
        for g in page:
            for lo in g.locations:
                writer.writerow([g.hash, g.size, g.ext, lo.root, lo.rel_path, lo.is_primary, lo.is_leftover])
                rows += 1
        offset += _CSV_CHUNK
        if offset >= total:
            return rows
