"""Sign the meshes stored inside slicer scene files and match them to mesh files.

A Lychee scene (.lys) holds a copy of each model it was built from. `scan_scenes` signs those
copies the same way `scan_signatures` signs STL and OBJ files; `scene_report` then says which
indexed mesh files each scene was built from. Sources are read only through `open_ro`; the
report only reads the database.
"""

from __future__ import annotations

import bisect
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from haversack.config import Config
from haversack.db.models import File, MeshSignature, SceneMesh, SceneSignature, utcnow
from haversack.meshdup.lys import LysError, read_lys
from haversack.meshdup.meshio import DEFAULT_MAX_TRIANGLES
from haversack.meshdup.signature import MAX_SIZE_DIFF, SIGNATURE_VERSION, likely_same
from haversack.meshdup.store import (
    COMMIT_EVERY_SECONDS, DEFAULT_MAX_BYTES, GeoFile, ScanStats, _fingerprint_of, _live_files, signature_values,
)
from haversack.sources.locate import file_paths
from haversack.sources.readonly import open_ro

SCENE_EXTS = ("lys",)
# Bumped with the mesh signatures (the two are compared) and when the scene reader changes.
SCENE_VERSION = SIGNATURE_VERSION * 100 + 1
COMMIT_EVERY = 5  # a scene holds many meshes and can take a while


def _pending(session: Session):
    return (
        select(File)
        .outerjoin(SceneSignature, SceneSignature.file_id == File.id)
        .where(
            File.ext.in_(SCENE_EXTS),
            or_(SceneSignature.file_id.is_(None), SceneSignature.version < SCENE_VERSION),
        )
        .order_by(File.id)
    )


def compute_scene(session: Session, config: Config, f: File, max_bytes: int, max_triangles: int) -> dict:
    """Column values of the File's SceneSignature, plus its mesh rows under "mesh_rows".
    Never raises for a bad or missing file."""
    row: dict = {
        "file_id": f.id, "version": SCENE_VERSION, "status": "ok", "error": None,
        "meshes": 0, "skipped": 0, "helpers": 0, "has_preview": False, "mesh_rows": [],
    }
    if f.size > max_bytes:
        return {**row, "status": "too_large", "error": f"{f.size} bytes"}
    path = next(file_paths(session, config, f), None)
    if path is None:
        return {**row, "status": "unavailable"}
    try:
        with open_ro(path) as fh:
            data = fh.read(max_bytes + 1)
        if len(data) > max_bytes:
            return {**row, "status": "too_large", "error": "grew past the size limit"}
        contents = read_lys(data, max_triangles)
        del data
        mesh_rows = []
        for mesh in contents.meshes:
            values = signature_values(mesh.triangles)
            if values is not None:
                mesh_rows.append({"name": mesh.name, **values})
    except MemoryError as exc:
        return {**row, "status": "too_large", "error": f"{type(exc).__name__}: {exc}"}
    except (OSError, ValueError) as exc:  # LysError is a ValueError
        return {**row, "status": "unreadable", "error": f"{type(exc).__name__}: {exc}"}
    skipped = len(contents.skipped) + len(contents.meshes) - len(mesh_rows)
    reasons = sorted({why for _, why in contents.skipped})
    return {
        **row,
        "status": "ok" if mesh_rows else "empty",
        "error": "; ".join(reasons)[:500] or None,
        "meshes": len(mesh_rows), "skipped": skipped, "helpers": contents.helpers,
        "has_preview": contents.preview is not None, "mesh_rows": mesh_rows,
    }


def scan_scenes(
    session: Session,
    config: Config,
    *,
    limit: int | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_triangles: int = DEFAULT_MAX_TRIANGLES,
    progress: Callable[[ScanStats], None] | None = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> ScanStats:
    """Sign the meshes inside scene Files that lack a current scan. Resumable: run it again to go on."""
    stats = ScanStats()
    ids = list(session.scalars(_pending(session).with_only_columns(File.id)))
    todo = ids if limit is None else ids[:limit]
    batch: list[dict] = []
    last_commit = time.monotonic()

    def flush() -> None:
        nonlocal last_commit
        for row in batch:
            sig = session.get(SceneSignature, row["file_id"])
            if sig is None:
                sig = SceneSignature(file_id=row["file_id"])
                session.add(sig)
            for col in ("version", "status", "error", "meshes", "skipped", "helpers", "has_preview"):
                setattr(sig, col, row[col])
            sig.computed_at = utcnow()
            session.flush()
            session.execute(delete(SceneMesh).where(SceneMesh.file_id == row["file_id"]))
            session.add_all(SceneMesh(file_id=row["file_id"], **m) for m in row["mesh_rows"])
        session.commit()
        batch.clear()
        last_commit = time.monotonic()
        if progress is not None:
            progress(stats)

    for file_id in todo:
        f = session.get(File, file_id)
        if f is None:
            continue
        row = compute_scene(session, config, f, max_bytes, max_triangles)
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
class SceneMatch:
    tier: str  # same_geometry | moved | likely
    file: GeoFile


@dataclass
class SceneMeshLink:
    name: str
    triangles: int
    matches: list[SceneMatch]  # strongest tier only; several files when they hold the same shape


@dataclass
class SceneLink:
    file_id: int
    path: str
    skipped: int
    meshes: list[SceneMeshLink]

    @property
    def matched(self) -> int:
        return sum(1 for m in self.meshes if m.matches)


@dataclass
class SceneReport:
    by_status: dict[str, int]
    pending: int
    scenes: list[SceneLink] = field(default_factory=list)

    @property
    def meshes(self) -> int:
        return sum(len(s.meshes) for s in self.scenes)

    @property
    def matched(self) -> int:
        return sum(s.matched for s in self.scenes)


def scene_report(session: Session, *, likely: bool = True) -> SceneReport:
    """For each scanned scene, the indexed mesh files its meshes match, strongest tier first.

    A scene mesh is matched against every signed mesh file with a live copy: equal triangles,
    then equal triangles after moving, then (unless `likely` is off) a likely same shape. Only
    the strongest tier found is listed. Scenes with no live copy on an enabled root are left out.
    """
    by_status = dict(session.execute(
        select(SceneSignature.status, func.count()).where(SceneSignature.version == SCENE_VERSION)
        .group_by(SceneSignature.status)
    ).all())
    pending = session.execute(select(func.count()).select_from(_pending(session).subquery())).scalar_one()
    report = SceneReport(by_status=by_status, pending=pending)

    scene_paths = _live_files(session, SceneSignature)
    live = _live_files(session)
    sigs = [
        s for s in session.scalars(
            select(MeshSignature).where(MeshSignature.status == "ok", MeshSignature.version == SIGNATURE_VERSION)
            .order_by(MeshSignature.file_id)
        ) if s.file_id in live
    ]
    files = {f.id: f for f in session.scalars(select(File).where(File.kind == "mesh"))} if sigs else {}

    def geo_file(s: MeshSignature) -> GeoFile:
        f = files[s.file_id]
        path, copies = live[s.file_id]
        return GeoFile(f.id, f.size, f.ext, s.triangles or 0, path, copies)

    by_geo: dict[str, list[MeshSignature]] = defaultdict(list)
    by_centre: dict[str, list[MeshSignature]] = defaultdict(list)
    for s in sigs:
        by_geo[s.geometry_hash].append(s)
        if s.centered_hash is not None:
            by_centre[s.centered_hash].append(s)
    by_area = sorted(sigs, key=lambda s: (s.area or 0.0, s.file_id))
    areas = [s.area or 0.0 for s in by_area]
    prints: dict[int, object] = {}

    def likely_matches(mesh: SceneMesh) -> list[MeshSignature]:
        lo = bisect.bisect_left(areas, mesh.area * (1 - MAX_SIZE_DIFF) / (1 + MAX_SIZE_DIFF))
        hi = bisect.bisect_right(areas, mesh.area * (1 + MAX_SIZE_DIFF) / (1 - MAX_SIZE_DIFF))
        if lo >= hi:
            return []
        fp = _fingerprint_of(mesh)
        out = []
        for s in by_area[lo:hi]:
            other = prints.get(s.file_id)
            if other is None:
                other = prints[s.file_id] = _fingerprint_of(s)
            if likely_same(fp, other):
                out.append(s)
        return out

    scene_meshes: dict[int, list[SceneMesh]] = defaultdict(list)
    for m in session.scalars(select(SceneMesh).order_by(SceneMesh.file_id, SceneMesh.id)):
        scene_meshes[m.file_id].append(m)
    for scene in session.scalars(
        select(SceneSignature).where(SceneSignature.status == "ok", SceneSignature.version == SCENE_VERSION)
        .order_by(SceneSignature.file_id)
    ):
        if scene.file_id not in scene_paths:
            continue
        links = []
        for m in scene_meshes.get(scene.file_id, []):
            tier, found = "same_geometry", by_geo.get(m.geometry_hash, [])
            if not found and m.centered_hash is not None:
                tier, found = "moved", by_centre.get(m.centered_hash, [])
            if not found and likely:
                tier, found = "likely", likely_matches(m)
            links.append(SceneMeshLink(m.name, m.triangles, [SceneMatch(tier, geo_file(s)) for s in found]))
        report.scenes.append(SceneLink(scene.file_id, scene_paths[scene.file_id][0], scene.skipped, links))
    report.scenes.sort(key=lambda s: (-s.matched, s.file_id))
    return report
