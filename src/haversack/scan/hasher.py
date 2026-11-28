"""Resumable hashing: quick fingerprints, then full hashes of duplicate candidates.

Phase 1 fingerprints every Location lacking a `quick_fp`. Phase 2 full-hashes Locations
sharing `(size, quick_fp)` with another one. Phase 3 (`mode="all"`) full-hashes the rest.
Progress is committed in batches, so an interrupted run resumes where it stopped.
Source files are read only through `quick_fp` / `full_hash` (both use `open_ro`).
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from haversack.config import Config
from haversack.db.models import File, Location, SourceRoot
from haversack.scan.hashing import CHUNK, full_hash, quick_fp

COMMIT_EVERY_FILES = 200
COMMIT_EVERY_BYTES = 1 << 30
_QUICK_READ_MAX = 2 * CHUNK


@dataclass
class HashStats:
    fingerprinted: int = 0
    full_hashed: int = 0
    files_created: int = 0
    bytes_read: int = 0
    errors: int = 0


def _eligible(*extra):
    """Non-missing, non-member, non-empty Locations on enabled roots."""
    return and_(
        Location.missing.is_(False),
        Location.member_path.is_(None),
        Location.size > 0,
        SourceRoot.enabled.is_(True),
        *extra,
    )


def _abs_path(root_path: str, rel_path: str) -> Path:
    return Path(root_path).joinpath(*rel_path.split("/"))


def hash_pending(
    session: Session,
    config: Config,
    mode: Literal["candidates", "all"] = "candidates",
    progress: Callable[[HashStats], None] | None = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> HashStats:
    stats = HashStats()
    pending = {"files": 0, "bytes": 0}
    root_paths = {r.id: r.path for r in session.scalars(select(SourceRoot))}

    def flush() -> bool:
        """Commit; True means the caller asked to stop."""
        session.commit()
        pending["files"] = pending["bytes"] = 0
        if progress is not None:
            progress(stats)
        return should_stop()

    def tick(nbytes: int) -> bool:
        pending["files"] += 1
        pending["bytes"] += nbytes
        if pending["files"] < COMMIT_EVERY_FILES and pending["bytes"] < COMMIT_EVERY_BYTES:
            return False
        return flush()

    def ids_where(*extra) -> list[int]:
        stmt = select(Location.id).join(SourceRoot, SourceRoot.id == Location.root_id)
        return list(session.scalars(stmt.where(_eligible(*extra)).order_by(Location.id)))

    def locations(ids: list[int]) -> Iterator[tuple[Location, Path]]:
        for loc_id in ids:
            loc = session.get(Location, loc_id)
            if loc is not None:
                yield loc, _abs_path(root_paths[loc.root_id], loc.rel_path)

    def fail(loc: Location, exc: OSError) -> None:
        loc.error = f"{type(exc).__name__}: {exc}"
        stats.errors += 1

    # Phase 1: quick fingerprints.
    for loc, path in locations(ids_where(Location.quick_fp.is_(None))):
        nbytes = 0
        try:
            loc.quick_fp = quick_fp(path, loc.size)
        except OSError as exc:
            fail(loc, exc)
        else:
            loc.error = None
            stats.fingerprinted += 1
            nbytes = min(loc.size, _QUICK_READ_MAX)
            stats.bytes_read += nbytes
        if tick(nbytes):
            return stats

    def full_hash_all(ids: list[int]) -> bool:
        """Full-hash the given Locations; True means stop requested."""
        for loc, path in locations(ids):
            if loc.file_id is not None:
                continue
            nbytes = 0
            try:
                digest = full_hash(path)
            except OSError as exc:
                fail(loc, exc)
            else:
                nbytes = loc.size
                stats.bytes_read += nbytes
                stats.full_hashed += 1
                f = session.scalar(select(File).where(File.hash == digest))
                if f is None:
                    f = File(hash=digest, size=loc.size, ext=loc.ext, kind=loc.kind)
                    session.add(f)
                    session.flush()
                    stats.files_created += 1
                if f.size != loc.size:
                    loc.error = f"size mismatch: file {f.id} has size {f.size}, location has {loc.size}"
                    stats.errors += 1
                else:
                    loc.file_id = f.id
                    loc.error = None
            if tick(nbytes):
                return True
        return False

    # Phase 2: candidates sharing (size, quick_fp) with another Location.
    dup_groups = (
        select(Location.size, Location.quick_fp)
        .join(SourceRoot, SourceRoot.id == Location.root_id)
        .where(_eligible(Location.quick_fp.is_not(None)))
        .group_by(Location.size, Location.quick_fp)
        .having(func.count() >= 2)
        .subquery()
    )
    cand_ids = list(
        session.scalars(
            select(Location.id)
            .join(SourceRoot, SourceRoot.id == Location.root_id)
            .join(dup_groups, and_(Location.size == dup_groups.c.size, Location.quick_fp == dup_groups.c.quick_fp))
            .where(_eligible(Location.file_id.is_(None)))
            .order_by(Location.id)
        )
    )
    if full_hash_all(cand_ids):
        return stats

    # Phase 3: everything else.
    if mode == "all" and full_hash_all(ids_where(Location.file_id.is_(None))):
        return stats

    flush()
    return stats
