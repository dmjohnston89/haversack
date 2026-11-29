"""Unpack indexed archives into the archive cache and index their members as Locations.

Each distinct archive hash is extracted once into `<data_dir>/cache/archives/<hash>/`; every archive
Location with that hash gets its own member Locations (same root and rel_path, `member_path` set,
`archive_location_id` pointing at the archive). Archives nested among the members are unpacked one
level deeper and no further. A bad archive records its error on the archive Location and never stops
the run. Writing files is `extract.py`'s job alone; this module only reads sources (via `full_hash`).
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from sqlalchemy import or_, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, aliased

from haversack.archives.extract import ArchiveError, MemberInfo, extract_archive, list_members, volume_role
from haversack.archives.paths import cache_dir, member_cache_path
from haversack.config import Config
from haversack.db.models import File, Location, SourceRoot
from haversack.kinds import kind_for_ext
from haversack.scan.hashing import full_hash
from haversack.sources.readonly import is_junk

logger = logging.getLogger("haversack.unpack")

_RETRY_OK = or_(Location.unpack_error.is_(None), Location.unpack_retryable.is_(True))
MAX_DEPTH = 1  # archives nested in an archive's members are unpacked; theirs are only recorded


@dataclass
class UnpackStats:
    archives: int = 0  # archives actually extracted (cache folders created)
    members: int = 0  # member rows reconciled
    bytes_written: int = 0
    skipped: int = 0  # unsafe entries left out
    failed: int = 0
    covered: int = 0  # later volumes of multi-part sets, opened through their first volume


def _fail(session: Session, stats: UnpackStats, loc: Location, message: str, retryable: bool = False) -> None:
    """Record why `loc` could not be unpacked, apart from `error` (the hasher resets that one)."""
    loc.unpack_error = message
    loc.unpack_retryable = retryable
    loc.unpack_attempted_at = datetime.now(timezone.utc)
    stats.failed += 1
    try:
        session.commit()
    except Exception:  # e.g. a locked database: the archive stays eligible and is tried again next run
        logger.warning("could not record the unpack failure of location %s", loc.id, exc_info=True)
        session.rollback()


def _clear_failure(loc: Location) -> None:
    loc.unpack_error = None
    loc.unpack_retryable = False
    loc.unpack_attempted_at = None


def _succeeded(loc: Location) -> None:
    """Unpacked (or already unpacked): no failure, but an attempt on record, so it is not "never tried"."""
    _clear_failure(loc)
    loc.unpack_attempted_at = datetime.now(timezone.utc)


def _ensure_hash(session: Session, stats: UnpackStats, loc: Location, path: Path) -> File | None:
    """The File for `loc`, hashing it now if the hasher has not (archives are rarely duplicate candidates)."""
    if loc.file_id is not None:
        return session.get(File, loc.file_id)
    try:
        digest = full_hash(path)
    except OSError as exc:
        _fail(session, stats, loc, f"cannot read archive: {type(exc).__name__}: {exc}", retryable=True)
        return None
    f = session.scalars(select(File).where(File.hash == digest)).first()
    if f is None:
        f = File(hash=digest, size=loc.size, ext=loc.ext, kind=loc.kind)
        session.add(f)
        session.flush()
    if f.size != loc.size:
        _fail(session, stats, loc, f"size mismatch: file {f.id} has size {f.size}, location has {loc.size}")
        return None
    loc.file_id = f.id
    session.commit()
    return f


def _mark_missing(session: Session, archive_ids: list[int]) -> None:
    if archive_ids:
        session.execute(update(Location).where(Location.archive_location_id.in_(archive_ids)).values(missing=True))


def _sync_members(session: Session, stats: UnpackStats, loc: Location, infos: list[MemberInfo]) -> None:
    prefix = f"{loc.member_path}/" if loc.member_path is not None else ""
    existing = {
        r.member_path: r
        for r in session.scalars(
            select(Location).where(
                Location.root_id == loc.root_id, Location.rel_path == loc.rel_path, Location.member_path.is_not(None)
            )
        )
    }
    now = datetime.now(timezone.utc)
    seen: set[str] = set()
    changed_archives: list[int] = []
    kept = 0
    for info in infos:
        if is_junk(info.member_path):  # __MACOSX, ._x, .DS_Store ...: never indexed, like loose junk
            continue
        kept += 1
        member_path = prefix + info.member_path
        seen.add(member_path)
        ext = PurePosixPath(info.member_path).suffix.lstrip(".").lower()
        row = existing.get(member_path)
        if row is None:
            session.add(Location(
                root_id=loc.root_id, rel_path=loc.rel_path, member_path=member_path, archive_location_id=loc.id,
                size=info.size, mtime_ns=info.mtime_ns, ext=ext, kind=kind_for_ext(ext),
                is_leftover=loc.is_leftover, priority=loc.priority, first_seen=now, last_seen=now, missing=False,
            ))
            continue
        if (row.size, row.mtime_ns) != (info.size, info.mtime_ns):
            row.size, row.mtime_ns = info.size, info.mtime_ns
            row.quick_fp = row.file_id = row.error = None
            _clear_failure(row)  # a changed nested archive deserves a fresh attempt
            changed_archives.append(row.id)
        row.archive_location_id = loc.id
        row.ext, row.kind = ext, kind_for_ext(ext)
        row.is_leftover, row.priority = loc.is_leftover, loc.priority
        row.last_seen, row.missing = now, False
    for member_path, row in existing.items():
        if member_path not in seen and row.archive_location_id == loc.id:
            row.missing = True
            changed_archives.append(row.id)
    session.flush()
    _mark_missing(session, changed_archives)
    stats.members += kept


def _retire_junk_members(session: Session, loc: Location) -> None:
    """Mark junk member rows of `loc` missing (older runs indexed them), with anything nested in them."""
    prefix = f"{loc.member_path}/" if loc.member_path is not None else ""
    rows = session.scalars(
        select(Location).where(Location.archive_location_id == loc.id, Location.missing.is_(False))
    ).all()
    junk = [r for r in rows if is_junk((r.member_path or "")[len(prefix):])]
    for r in junk:
        r.missing = True
    _mark_missing(session, [r.id for r in junk])


def _has_members(session: Session, loc: Location) -> bool:
    return (
        session.scalars(
            select(Location.id)
            .where(Location.archive_location_id == loc.id, Location.missing.is_(False))
            .limit(1)
        ).first()
        is not None
    )


def _unpack_one(
    session: Session, config: Config, stats: UnpackStats, loc: Location, path: Path, depth: int
) -> None:
    if volume_role((loc.member_path or loc.rel_path).rsplit("/", 1)[-1]) == "later":
        stats.covered += 1
        return
    file = _ensure_hash(session, stats, loc, path)
    if file is None:
        return
    dest = cache_dir(config, file.hash)
    try:
        if not (dest.exists() and _has_members(session, loc)):
            extracted = None
            if dest.exists():  # already extracted for another Location (or an interrupted run)
                infos = list_members(dest)
            else:
                extracted = extract_archive(
                    path, dest, max_bytes=config.max_unpack_bytes, min_free=config.min_free_bytes
                )
                infos = extracted.members
            _sync_members(session, stats, loc, infos)
            _succeeded(loc)
            session.commit()
            if extracted is not None:  # counted once the rows are safely committed
                stats.archives += 1
                stats.bytes_written += extracted.bytes_written
                stats.skipped += len(extracted.skipped)
        else:  # already unpacked: just keep inherited attributes current
            _retire_junk_members(session, loc)
            session.execute(
                update(Location)
                .where(Location.archive_location_id == loc.id)
                .values(is_leftover=loc.is_leftover, priority=loc.priority)
            )
            _succeeded(loc)
            session.commit()
    except Exception as exc:  # one bad archive (or one DB error) never stops the run
        session.rollback()
        # Anything that is not a verdict on the archive itself (locked DB, I/O trouble) is worth retrying.
        retryable = exc.retryable if isinstance(exc, ArchiveError) else isinstance(exc, (OperationalError, OSError))
        _fail(session, stats, loc, str(exc) if isinstance(exc, ArchiveError) else f"{type(exc).__name__}: {exc}", retryable)
        return
    if depth < MAX_DEPTH:
        children = session.scalars(
            select(Location)
            .where(
                Location.archive_location_id == loc.id,
                Location.kind == "archive",
                Location.missing.is_(False),
                _RETRY_OK,
            )
            .order_by(Location.member_path, Location.id)
        ).all()
        for child in children:
            child_path = member_cache_path(session, config, child)
            if child_path is not None:
                _unpack_one(session, config, stats, child, child_path, depth + 1)


# Top-level Locations an unpack run looks at: archives by kind, plus split-volume parts by name
# (".001", ".0001", ".r00" map to kind "other"). unpack_pending and unpack_wanted share this selection,
# so anything "wanted" is always visited (and records an attempt), never left to re-queue itself.
_ARCHIVE_LIKE = or_(
    Location.kind == "archive",
    Location.rel_path.op("GLOB")("*.[0-9][0-9][0-9]*"),
    Location.rel_path.op("GLOB")("*.[rR][0-9][0-9]*"),
)


def _unpack_role(kind: str, name: str) -> str | None:
    """"open" (unpack it), "covered" (a later volume, opened through its first) or None (not an archive)."""
    role = volume_role(name)
    if role == "later":
        return "covered"
    if kind == "archive" or role == "first":
        return "open"
    return None


def unpack_pending(
    session: Session, config: Config, progress: Callable[[UnpackStats], None] | None = None
) -> UnpackStats:
    stats = UnpackStats()
    root_paths = {r.id: r.path for r in session.scalars(select(SourceRoot).where(SourceRoot.enabled.is_(True)))}
    rows = session.execute(
        select(Location.id, Location.kind, Location.rel_path)
        .join(SourceRoot, SourceRoot.id == Location.root_id)
        .where(
            _ARCHIVE_LIKE,
            Location.member_path.is_(None),
            Location.missing.is_(False),
            SourceRoot.enabled.is_(True),
            _RETRY_OK,
        )
        # Path order, not insertion order: ids follow the scanner's walk, which is name-sorted on
        # NTFS but unordered on ext4, so runs (and tests) behave the same on every platform.
        .order_by(Location.root_id, Location.rel_path, Location.id)
    ).all()
    ids = [lid for lid, kind, rel in rows if _unpack_role(kind, rel.rsplit("/", 1)[-1]) is not None]
    for loc_id in ids:
        loc = session.get(Location, loc_id)
        root_path = root_paths.get(loc.root_id) if loc is not None else None
        if root_path is None:
            continue
        path = Path(root_path).joinpath(*loc.rel_path.split("/"))
        _unpack_one(session, config, stats, loc, path, 0)
        if progress is not None:
            progress(stats)
    return stats


def unpack_wanted(session: Session, *, retry_failed: bool) -> bool:
    """Whether an unpack run has work: a live archive (an archive, or a split set's first volume, on an
    enabled root; or an archive among a top-level archive's members) with no live members yet.

    retry_failed=True (a scan, a manual group): any archive the retry rules allow, retryable failures
    included. retry_failed=False (after a hash job): only archives never attempted, so an unpack run's own
    hash job never queues another unpack (every archive an unpack run visits records an attempt).
    """
    parent = aliased(Location)
    eligible = _RETRY_OK if retry_failed else (
        Location.unpack_error.is_(None) & Location.unpack_attempted_at.is_(None)
    )
    top = Location.member_path.is_(None) & _ARCHIVE_LIKE
    nested = (
        Location.member_path.is_not(None) & (Location.kind == "archive")
        & parent.member_path.is_(None) & parent.missing.is_(False)
    )
    if not retry_failed:
        nested = nested & parent.unpack_error.is_(None)  # a failed parent's run never reaches its members
    rows = session.execute(
        select(Location.id, Location.kind, Location.rel_path, Location.member_path)
        .join(SourceRoot, SourceRoot.id == Location.root_id)
        .outerjoin(parent, parent.id == Location.archive_location_id)
        .where(Location.missing.is_(False), SourceRoot.enabled.is_(True), eligible, or_(top, nested))
    ).all()
    wanted = []
    for lid, kind, rel, member in rows:
        if _unpack_role(kind, (member or rel).rsplit("/", 1)[-1]) == "open":
            wanted.append(lid)
    if not wanted:
        return False
    with_members = set(session.scalars(
        select(Location.archive_location_id).distinct()
        .where(Location.archive_location_id.is_not(None), Location.missing.is_(False))
    ))
    return any(lid not in with_members for lid in wanted)
