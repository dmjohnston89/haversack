"""Compute mesh signatures for indexed files and report geometry duplicates.

`scan_signatures` reads sources only through `open_ro` and holds no write transaction while it
reads: results are collected, then written and committed in batches, so it can be stopped and
resumed. The report functions only read the database. Nothing here ever changes or removes a file.
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from haversack.config import Config
from haversack.db.models import File, Location, MeshSignature, SourceRoot, utcnow
from haversack.meshdup.meshio import DEFAULT_MAX_TRIANGLES, MESH_EXTS, TooManyTriangles, read_mesh
from haversack.meshdup.signature import (
    MAX_SIZE_DIFF, SIGNATURE_VERSION, Fingerprint, centered_hash, fingerprint, geometry_hash, likely_same,
)
from haversack.sources.locate import file_paths
from haversack.sources.readonly import open_ro

DEFAULT_MAX_BYTES = 300 * 1024**2
COMMIT_EVERY = 25
COMMIT_EVERY_SECONDS = 30.0


@dataclass
class ScanStats:
    done: int = 0
    ok: int = 0
    skipped: dict[str, int] = field(default_factory=dict)  # status -> count, for everything but "ok"
    remaining: int = 0


def _pending(session: Session):
    return (
        select(File)
        .outerjoin(MeshSignature, MeshSignature.file_id == File.id)
        .where(
            File.kind == "mesh",
            File.ext.in_(MESH_EXTS),
            or_(MeshSignature.file_id.is_(None), MeshSignature.version < SIGNATURE_VERSION),
        )
        .order_by(File.id)
    )


def signature_values(tris: np.ndarray) -> dict | None:
    """The signature columns for one mesh's triangles, or None when it has no usable triangle."""
    ghash = geometry_hash(tris)
    fp = fingerprint(tris) if ghash is not None else None
    if ghash is None or fp is None:
        return None
    return {
        "geometry_hash": ghash, "centered_hash": centered_hash(tris), "triangles": fp.triangles,
        "size_x": fp.size[0], "size_y": fp.size[1], "size_z": fp.size[2],
        "area": fp.area, "volume": fp.volume, "d2": fp.d2.tobytes(), "radial": fp.radial.tobytes(),
    }


def compute_signature(session: Session, config: Config, f: File, max_bytes: int, max_triangles: int) -> dict:
    """Column values of the File's MeshSignature. Never raises for a bad or missing file."""
    row: dict = {"file_id": f.id, "version": SIGNATURE_VERSION, "status": "ok", "error": None}
    if f.size > max_bytes:
        return {**row, "status": "too_large", "error": f"{f.size} bytes"}
    path = next(file_paths(session, config, f), None)
    if path is None:
        return {**row, "status": "unavailable"}
    try:
        with open_ro(path) as fh:
            tris = read_mesh(fh, f.ext, max_triangles)
    except TooManyTriangles as exc:
        return {**row, "status": "too_large", "error": str(exc)}
    except (OSError, ValueError, MemoryError) as exc:
        return {**row, "status": "unreadable", "error": f"{type(exc).__name__}: {exc}"}
    try:
        values = signature_values(tris)
    except MemoryError as exc:
        return {**row, "status": "too_large", "error": f"{type(exc).__name__}: {exc}"}
    if values is None:
        return {**row, "status": "empty"}
    return {**row, **values}


def scan_signatures(
    session: Session,
    config: Config,
    *,
    limit: int | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_triangles: int = DEFAULT_MAX_TRIANGLES,
    progress: Callable[[ScanStats], None] | None = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> ScanStats:
    """Compute signatures for mesh Files that lack a current one. Resumable: run it again to go on."""
    stats = ScanStats()
    ids = list(session.scalars(_pending(session).with_only_columns(File.id)))
    todo = ids if limit is None else ids[:limit]
    batch: list[dict] = []
    last_commit = time.monotonic()

    def flush() -> None:
        nonlocal last_commit
        for row in batch:
            sig = session.get(MeshSignature, row["file_id"])
            if sig is None:
                sig = MeshSignature(file_id=row["file_id"])
                session.add(sig)
            for col in MeshSignature.__table__.columns.keys():
                if col not in ("file_id", "computed_at"):
                    setattr(sig, col, row.get(col))
            sig.computed_at = utcnow()
        session.commit()
        batch.clear()
        last_commit = time.monotonic()
        if progress is not None:
            progress(stats)

    for file_id in todo:
        f = session.get(File, file_id)
        if f is None:
            continue
        row = compute_signature(session, config, f, max_bytes, max_triangles)
        batch.append(row)
        stats.done += 1
        if row["status"] == "ok":
            stats.ok += 1
        else:
            stats.skipped[row["status"]] = stats.skipped.get(row["status"], 0) + 1
        if len(batch) >= COMMIT_EVERY or time.monotonic() - last_commit >= COMMIT_EVERY_SECONDS:
            flush()
            if should_stop():
                break
    if batch:
        flush()
    stats.remaining = len(ids) - stats.done
    return stats


# ---------------------------------------------------------------- report

@dataclass
class GeoFile:
    file_id: int
    size: int
    ext: str
    triangles: int
    path: str  # "<root>:<rel path>" of the best live copy, "" if none
    copies: int


@dataclass
class GeoGroup:
    tier: str  # same_geometry | moved | likely
    files: list[GeoFile]

    @property
    def spare_bytes(self) -> int:
        """Bytes of every file but the largest: what keeping one of them would free."""
        return sum(f.size for f in self.files) - max(f.size for f in self.files)


@dataclass
class GeoReport:
    signatures: int
    by_status: dict[str, int]
    pending: int
    groups: list[GeoGroup]
    comparisons: int
    truncated: bool  # the likely tier stopped at max_comparisons


def _live_files(session: Session, table=MeshSignature) -> dict[int, tuple[str, int]]:
    """file_id -> (best "<root>:<rel path>", live copy count) of the files with an "ok" row in
    `table`, enabled roots only."""
    rows = session.execute(
        select(Location.file_id, SourceRoot.name, Location.rel_path, Location.member_path)
        .join(SourceRoot, SourceRoot.id == Location.root_id)
        .join(table, table.file_id == Location.file_id)
        .where(Location.missing.is_(False), SourceRoot.enabled.is_(True), table.status == "ok")
        .order_by(Location.is_leftover, Location.priority.desc(), Location.id)
    )
    out: dict[int, tuple[str, int]] = {}
    for file_id, root, rel, member in rows:
        path = f"{root}:{rel}" + (f"!{member}" if member else "")
        best, n = out.get(file_id, (path, 0))
        out[file_id] = (best, n + 1)
    return out


def _fingerprint_of(sig) -> Fingerprint:
    return Fingerprint(
        triangles=sig.triangles or 0,
        size=(sig.size_x or 0.0, sig.size_y or 0.0, sig.size_z or 0.0),
        area=sig.area or 0.0,
        volume=sig.volume or 0.0,
        d2=np.frombuffer(sig.d2, dtype=np.float32),
        radial=np.frombuffer(sig.radial, dtype=np.float32),
    )


class _Union:
    def __init__(self) -> None:
        self.parent: dict[int, int] = {}

    def find(self, x: int) -> int:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def join(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def geometry_report(session: Session, *, likely: bool = True, max_comparisons: int = 5_000_000) -> GeoReport:
    """Groups of different files holding the same shape, strongest tier first.

    `same_geometry` groups list every file. The `moved` and `likely` groups list one file per
    distinct geometry, and a pair already reported as moved is not repeated as likely.
    Files with no live copy on an enabled root are left out.
    """
    by_status = dict(session.execute(
        select(MeshSignature.status, func.count()).where(MeshSignature.version == SIGNATURE_VERSION)
        .group_by(MeshSignature.status)
    ).all())
    pending = session.execute(select(func.count()).select_from(_pending(session).subquery())).scalar_one()
    live = _live_files(session)
    sigs = [
        s for s in session.scalars(
            select(MeshSignature).where(MeshSignature.status == "ok", MeshSignature.version == SIGNATURE_VERSION)
            .order_by(MeshSignature.file_id)
        ) if s.file_id in live
    ]
    files = {f.id: f for f in session.scalars(select(File).where(File.id.in_([s.file_id for s in sigs])))} if sigs else {}

    def geo_file(s: MeshSignature) -> GeoFile:
        f = files[s.file_id]
        path, copies = live[s.file_id]
        return GeoFile(f.id, f.size, f.ext, s.triangles or 0, path, copies)

    groups: list[GeoGroup] = []

    by_geo: dict[str, list[MeshSignature]] = defaultdict(list)
    for s in sigs:
        by_geo[s.geometry_hash].append(s)
    for members in by_geo.values():
        if len(members) > 1:
            groups.append(GeoGroup("same_geometry", [geo_file(s) for s in members]))
    # From here on one file (the lowest id) stands for each distinct geometry.
    reps = [members[0] for members in by_geo.values()]

    by_centre: dict[str, list[MeshSignature]] = defaultdict(list)
    for s in reps:
        if s.centered_hash is not None:
            by_centre[s.centered_hash].append(s)
    for members in by_centre.values():
        if len(members) > 1:
            groups.append(GeoGroup("moved", [geo_file(s) for s in members]))

    comparisons = 0
    truncated = False
    if likely:
        # Ordered by area: only near neighbours can match.
        reps.sort(key=lambda s: (s.area or 0.0, s.file_id))
        prints = [_fingerprint_of(s) for s in reps]
        union = _Union()
        linked: set[int] = set()
        for i, a in enumerate(prints):
            ceiling = a.area * (1 + MAX_SIZE_DIFF) / (1 - MAX_SIZE_DIFF)
            for j in range(i + 1, len(prints)):
                b = prints[j]
                if b.area > ceiling:
                    break
                if reps[i].centered_hash is not None and reps[i].centered_hash == reps[j].centered_hash:
                    continue  # already reported as moved
                comparisons += 1
                if likely_same(a, b):
                    union.join(i, j)
                    linked.update((i, j))
                if comparisons >= max_comparisons:
                    truncated = True
                    break
            if truncated:
                break
        clusters: dict[int, list[int]] = defaultdict(list)
        for i in sorted(linked):
            clusters[union.find(i)].append(i)
        for members in clusters.values():
            groups.append(GeoGroup("likely", [geo_file(reps[i]) for i in members]))

    rank = {"same_geometry": 0, "moved": 1, "likely": 2}
    groups.sort(key=lambda g: (rank[g.tier], -g.spare_bytes, g.files[0].file_id))
    return GeoReport(
        signatures=sum(by_status.values()), by_status=by_status, pending=pending,
        groups=groups, comparisons=comparisons, truncated=truncated,
    )
