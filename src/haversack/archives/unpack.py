"""Unpack indexed archives into the archive cache and index their members as Locations.

Each distinct archive hash is extracted once into `<data_dir>/cache/archives/<hash>/`; every archive
Location with that hash gets its own member Locations (same root and rel_path, `member_path` set,
`archive_location_id` pointing at the archive). Archives nested among the members are unpacked one
level deeper and no further. A bad archive records its error on the archive Location and never stops
the run. Writing files is `extract.py`'s job alone; this module only reads sources (via `full_hash`).
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from sqlalchemy import not_, or_, select, update
from sqlalchemy.orm import Session

from haversack.archives.extract import ArchiveError, MemberInfo, extract_archive, list_members, volume_role
from haversack.archives.paths import cache_dir, member_cache_path
from haversack.config import Config
from haversack.db.models import File, Location, SourceRoot
from haversack.kinds import kind_for_ext
from haversack.scan.hashing import full_hash

ERROR_PREFIX = "unpack: "
MAX_DEPTH = 1  # archives nested in an archive's members are unpacked; theirs are only recorded


@dataclass
class UnpackStats:
    archives: int = 0  # archives actually extracted (cache folders created)
    members: int = 0  # member rows reconciled
    bytes_written: int = 0
    skipped: int = 0  # unsafe entries left out
    failed: int = 0
    covered: int = 0  # later volumes of multi-part sets, opened through their first volume


def _fail(session: Session, stats: UnpackStats, loc: Location, message: str) -> None:
    loc.error = ERROR_PREFIX + message
    stats.failed += 1
    session.commit()


def _ensure_hash(session: Session, stats: UnpackStats, loc: Location, path: Path) -> File | None:
    """The File for `loc`, hashing it now if the hasher has not (archives are rarely duplicate candidates)."""
    if loc.file_id is not None:
        return session.get(File, loc.file_id)
    try:
        digest = full_hash(path)
    except OSError as exc:
        _fail(session, stats, loc, f"cannot read archive: {type(exc).__name__}: {exc}")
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
    for info in infos:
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
    stats.members += len(infos)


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
    name = (loc.member_path or loc.rel_path).rsplit("/", 1)[-1]
    if volume_role(name) == "later":
        stats.covered += 1
        return
    file = _ensure_hash(session, stats, loc, path)
    if file is None:
        return
    dest = cache_dir(config, file.hash)
    if not (dest.exists() and _has_members(session, loc)):
        try:
            if dest.exists():  # already extracted for another Location (or an interrupted run)
                infos = list_members(dest)
            else:
                result = extract_archive(
                    path, dest, max_bytes=config.max_unpack_bytes, min_free=config.min_free_bytes
                )
                infos = result.members
                stats.archives += 1
                stats.bytes_written += result.bytes_written
                stats.skipped += len(result.skipped)
        except Exception as exc:  # one bad archive never stops the run
            message = str(exc) if isinstance(exc, ArchiveError) else f"{type(exc).__name__}: {exc}"
            _fail(session, stats, loc, message)
            return
        loc.error = None
        _sync_members(session, stats, loc, infos)
        session.commit()
    else:  # already unpacked: just keep inherited attributes current
        session.execute(
            update(Location)
            .where(Location.archive_location_id == loc.id)
            .values(is_leftover=loc.is_leftover, priority=loc.priority)
        )
        session.commit()
    if depth < MAX_DEPTH:
        children = session.scalars(
            select(Location)
            .where(
                Location.archive_location_id == loc.id,
                Location.kind == "archive",
                Location.missing.is_(False),
                or_(Location.error.is_(None), not_(Location.error.like(ERROR_PREFIX + "%"))),
            )
            .order_by(Location.id)
        ).all()
        for child in children:
            child_path = member_cache_path(session, config, child)
            if child_path is not None:
                _unpack_one(session, config, stats, child, child_path, depth + 1)


def unpack_pending(
    session: Session, config: Config, progress: Callable[[UnpackStats], None] | None = None
) -> UnpackStats:
    stats = UnpackStats()
    root_paths = {r.id: r.path for r in session.scalars(select(SourceRoot).where(SourceRoot.enabled.is_(True)))}
    ids = list(
        session.scalars(
            select(Location.id)
            .join(SourceRoot, SourceRoot.id == Location.root_id)
            .where(
                Location.kind == "archive",
                Location.member_path.is_(None),
                Location.missing.is_(False),
                SourceRoot.enabled.is_(True),
                or_(Location.error.is_(None), not_(Location.error.like(ERROR_PREFIX + "%"))),
            )
            .order_by(Location.id)
        )
    )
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
