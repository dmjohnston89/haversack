"""Resumable hashing: quick fingerprints, then full hashes of duplicate candidates.

Phase 1 fingerprints every Location lacking a `quick_fp`. Phase 2 full-hashes Locations
of at least `config.min_dup_size` bytes sharing `(size, quick_fp)` with another one.
Phase 3 (`mode="all"`) full-hashes the rest; with `full_where` it full-hashes the rest of just the
Locations matching that clause (the import-inbox scopes), whatever the mode.

Source reads happen with no write transaction open: results are collected in memory and
applied together, then committed in batches, so an interrupted run resumes where it stopped
and other writers (API, worker, scans) are never blocked by slow source I/O.
Source files are read only through `quick_fp` / `full_hash` (both use `open_ro`). Archive members
(`member_path` set) are read the same way from `<data_dir>/cache/archives/<archive hash>/`.
"""

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from haversack.archives.paths import member_cache_path
from haversack.config import Config
from haversack.db.models import File, Location, SourceRoot
from haversack.scan.hashing import CHUNK, full_hash, quick_fp

logger = logging.getLogger("haversack.hasher")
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
    members_unresolved: int = 0  # archive members whose archive has no hash yet, so no cache path


def _eligible(*extra):
    """Non-missing, non-empty Locations (archive members included) on enabled roots."""
    return and_(
        Location.missing.is_(False),
        Location.size > 0,
        SourceRoot.enabled.is_(True),
        *extra,
    )


def _abs_path(root_path: str, rel_path: str) -> Path:
    return Path(root_path).joinpath(*rel_path.split("/"))


def _error(exc: OSError) -> str:
    return f"{type(exc).__name__}: {exc}"


def _hash_pending(
    session: Session,
    config: Config,
    mode: Literal["candidates", "all"] = "candidates",
    progress: Callable[[HashStats], None] | None = None,
    should_stop: Callable[[], bool] = lambda: False,
    full_where=None,
) -> HashStats:
    stats = HashStats()
    unresolved: set[int] = set()  # archive members skipped because their archive has no hash
    # Results read from sources but not yet written: (location, quick_fp, digest, error).
    batch: list[tuple[Location, str | None, str | None, str | None]] = []
    pending_bytes = 0
    root_paths = {r.id: r.path for r in session.scalars(select(SourceRoot))}

    def apply() -> None:
        """Write the batch's results; File rows are get-or-created once per digest."""
        digests = {d for _, _, d, _ in batch if d is not None}
        files: dict[str, File] = {}
        if digests:
            files = {f.hash: f for f in session.scalars(select(File).where(File.hash.in_(digests)))}
        for loc, fp, digest, error in batch:
            if error is not None:
                loc.error = error
                stats.errors += 1
            elif fp is not None:
                loc.quick_fp = fp
                loc.error = None
            elif digest is not None:
                f = files.get(digest)
                if f is None:
                    f = files[digest] = File(hash=digest, size=loc.size, ext=loc.ext, kind=loc.kind)
                    session.add(f)
                    session.flush()
                    stats.files_created += 1
                if f.size != loc.size:
                    loc.error = f"size mismatch: file {f.id} has size {f.size}, location has {loc.size}"
                    stats.errors += 1
                else:
                    loc.file_id = f.id
                    loc.error = None

    def commit() -> bool:
        """Apply and commit the batch; True means the caller asked to stop."""
        nonlocal pending_bytes
        if not batch:
            return False
        apply()
        session.commit()
        batch.clear()
        pending_bytes = 0
        if progress is not None:
            progress(stats)
        return should_stop()

    def tick(item: tuple, nbytes: int) -> bool:
        nonlocal pending_bytes
        batch.append(item)
        pending_bytes += nbytes
        if len(batch) < COMMIT_EVERY_FILES and pending_bytes < COMMIT_EVERY_BYTES:
            return False
        return commit()

    def ids_where(*extra) -> list[int]:
        stmt = select(Location.id).join(SourceRoot, SourceRoot.id == Location.root_id)
        return list(session.scalars(stmt.where(_eligible(*extra)).order_by(Location.id)))

    def locations(ids: list[int]) -> Iterator[tuple[Location, Path]]:
        # Nothing is modified until apply(), so these loads never autoflush a write.
        for loc_id in ids:
            loc = session.get(Location, loc_id)
            if loc is None:
                continue
            if loc.member_path is not None:  # archive member: read from its unpacked copy in the cache
                cached = member_cache_path(session, config, loc)
                if cached is not None:
                    yield loc, cached
                else:
                    unresolved.add(loc.id)
                    stats.members_unresolved = len(unresolved)
                continue
            root_path = root_paths.get(loc.root_id)
            if root_path is None:  # root added after this run started; next run picks it up
                continue
            yield loc, _abs_path(root_path, loc.rel_path)

    # Phase 1: quick fingerprints.
    for loc, path in locations(ids_where(Location.quick_fp.is_(None))):
        try:
            fp = quick_fp(path, loc.size)
        except OSError as exc:
            stop = tick((loc, None, None, _error(exc)), 0)
        else:
            stats.fingerprinted += 1
            nbytes = min(loc.size, _QUICK_READ_MAX)
            stats.bytes_read += nbytes
            stop = tick((loc, fp, None, None), nbytes)
        if stop:
            return stats
    if commit():  # phase 2 selects on the committed fingerprints
        return stats

    def full_hash_all(ids: list[int]) -> bool:
        """Full-hash the given Locations; True means stop requested."""
        for loc, path in locations(ids):
            if loc.file_id is not None:
                continue
            try:
                digest = full_hash(path)
            except OSError as exc:
                stop = tick((loc, None, None, _error(exc)), 0)
            else:
                stats.bytes_read += loc.size
                stats.full_hashed += 1
                stop = tick((loc, None, digest, None), loc.size)
            if stop:
                return True
        return commit()

    # Phase 2: candidates sharing (size, quick_fp) with another Location; tiny files never form groups.
    candidate = _eligible(Location.quick_fp.is_not(None), Location.size >= config.min_dup_size)
    dup_groups = (
        select(Location.size, Location.quick_fp)
        .join(SourceRoot, SourceRoot.id == Location.root_id)
        .where(candidate)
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
    if mode == "all":
        full_hash_all(ids_where(Location.file_id.is_(None)))
    elif full_where is not None:
        full_hash_all(ids_where(Location.file_id.is_(None), full_where))
    return stats


def hash_pending(
    session: Session,
    config: Config,
    mode: Literal["candidates", "all"] = "candidates",
    progress: Callable[[HashStats], None] | None = None,
    should_stop: Callable[[], bool] = lambda: False,
    full_where=None,
) -> HashStats:
    """Hash pending Locations; `full_where` (a SQL clause on Location) also full-hashes every match."""
    stats = _hash_pending(session, config, mode, progress, should_stop, full_where)
    if stats.members_unresolved:
        logger.warning("%d archive member(s) skipped: their archive has no hash yet", stats.members_unresolved)
    return stats
