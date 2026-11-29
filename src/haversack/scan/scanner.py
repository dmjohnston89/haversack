"""Incremental scanner: walks a root (read-only) and reconciles Location rows."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from haversack.archives.extract import volume_role
from haversack.config import Config
from haversack.db.models import Location, ScanRun, SourceRoot
from haversack.kinds import kind_for_ext
from haversack.sources.readonly import RootUnavailable, iter_entries, matches_any

def rel_name(rel_path: str) -> str:
    return rel_path.rsplit("/", 1)[-1]


COMMIT_EVERY = 1000
MAX_ERROR_LOG_LINES = 200
_MISSING_CHUNK = 500


@dataclass
class ScanStats:
    seen: int = 0
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    missing: int = 0
    errors: int = 0
    archives_touched: int = 0  # new or changed archive files; the worker queues an unpack job


def sync_roots(session: Session, config: Config) -> None:
    """Upsert SourceRoot rows from config by name; roots no longer in config are disabled."""
    existing = {r.name: r for r in session.scalars(select(SourceRoot))}
    configured = set()
    for rc in config.roots:
        configured.add(rc.name)
        row = existing.get(rc.name)
        if row is None:
            row = SourceRoot(name=rc.name)
            session.add(row)
        row.path = str(rc.path)
        row.kind = rc.kind
        row.priority = rc.priority
        row.enabled = rc.enabled
    for name, row in existing.items():
        if name not in configured:
            row.enabled = False
    session.commit()


def _norm_prefix(prefix: str) -> str:
    return prefix.replace("\\", "/").strip("/").lower()


def _priority_for(rel_path: str, default: int, overrides: list[tuple[str, int]]) -> int:
    low = rel_path.lower()
    for prefix, prio in overrides:  # sorted longest first
        if low == prefix or low.startswith(prefix + "/"):
            return prio
    return default


def _under_errored(rel_path: str, error_paths: set[str]) -> bool:
    return any(rel_path == p or rel_path.startswith(p + "/") for p in error_paths)


def scan_root(
    session: Session,
    config: Config,
    root_name: str,
    progress: Callable[[ScanStats], None] | None = None,
) -> ScanStats:
    root_cfg = next((r for r in config.roots if r.name == root_name), None)
    if root_cfg is None:
        raise ValueError(f"unknown root {root_name!r}")
    root_row = session.scalars(select(SourceRoot).where(SourceRoot.name == root_name)).one()
    root_id = root_row.id

    started = datetime.now(timezone.utc)
    run = ScanRun(root_id=root_id, started_at=started, status="running")
    session.add(run)
    session.commit()
    run_id = run.id

    stats = ScanStats()
    error_lines: list[str] = []
    error_paths: set[str] = set()

    def on_error(rel: str, exc: Exception) -> None:
        stats.errors += 1
        error_paths.add(rel)
        if len(error_lines) < MAX_ERROR_LOG_LINES:
            error_lines.append(f"{rel}: {type(exc).__name__}: {exc}")

    overrides = sorted(
        ((_norm_prefix(p), prio) for p, prio in root_cfg.priority_overrides), key=lambda o: len(o[0]), reverse=True
    )
    # rel_path -> (id, size, mtime_ns, missing, priority, is_leftover); walk rows only (no archive members).
    existing = {
        rel: (lid, size, mtime, missing, prio, left)
        for lid, rel, size, mtime, missing, prio, left in session.execute(
            select(
                Location.id, Location.rel_path, Location.size, Location.mtime_ns,
                Location.missing, Location.priority, Location.is_leftover,
            ).where(Location.root_id == root_id, Location.member_path.is_(None))
        )
    }
    seen_ids: set[int] = set()
    # Reconciled rows wait here until the commit point, so no write transaction stays open while walking.
    new_rows: list[Location] = []
    updates: list[dict] = []
    stale_archive_paths: list[str] = []  # rel_paths whose unpacked members are stale until the next unpack

    def retire_members(rel_paths: list[str]) -> None:
        """Mark every member row (nested ones included) under these archive paths missing."""
        if rel_paths:
            session.execute(
                update(Location)
                .where(Location.root_id == root_id, Location.rel_path.in_(rel_paths), Location.member_path.is_not(None))
                .values(missing=True)
            )

    def write_pending() -> None:
        session.add_all(new_rows)
        if updates:
            session.execute(update(Location), updates)  # executemany, by primary key
        retire_members(stale_archive_paths)
        new_rows.clear()
        updates.clear()
        stale_archive_paths.clear()

    status = "failed"
    try:
        for entry in iter_entries(root_cfg, on_error):
            stats.seen += 1
            rel = entry.rel_path
            kind = kind_for_ext(entry.ext)
            # parts of a split set (".7z.001", ".r00") are kind "other" but still start / retire unpacking
            archive_like = kind == "archive" or volume_role(rel_name(entry.rel_path)) != "single"
            prio = _priority_for(rel, root_cfg.priority, overrides)
            leftover = matches_any(rel, config.leftover_patterns)
            row = existing.get(rel)
            if row is None:
                new_rows.append(Location(
                    root_id=root_id, rel_path=rel, member_path=None, size=entry.size,
                    mtime_ns=entry.mtime_ns, ext=entry.ext, kind=kind, is_leftover=leftover,
                    priority=prio, first_seen=started, last_seen=started, missing=False,
                ))
                stats.new += 1
                stats.archives_touched += archive_like
            else:
                lid, size, mtime, _missing, old_prio, old_left = row
                seen_ids.add(lid)
                values: dict = {"id": lid, "last_seen": started, "missing": False}
                if size == entry.size and mtime == entry.mtime_ns:
                    stats.unchanged += 1
                    if _missing and archive_like:  # came back: its members must be revived by an unpack
                        stats.archives_touched += 1
                else:
                    values.update(
                        size=entry.size, mtime_ns=entry.mtime_ns, ext=entry.ext, kind=kind,
                        quick_fp=None, file_id=None, error=None,
                        unpack_error=None, unpack_retryable=False, unpack_attempted_at=None,
                    )
                    stats.changed += 1
                    if archive_like:
                        stats.archives_touched += 1
                        stale_archive_paths.append(rel)
                if old_prio != prio:
                    values["priority"] = prio
                if old_left != leftover:
                    values["is_leftover"] = leftover
                updates.append(values)
            if stats.seen % COMMIT_EVERY == 0:
                write_pending()
                session.commit()
                if progress:
                    progress(stats)

        write_pending()
        # Walk completed: mark rows the walk did not see, except under subtrees/files that errored.
        to_mark = [
            lid for rel, (lid, _s, _m, missing, _p, _l) in existing.items()
            if lid not in seen_ids and not missing and not _under_errored(rel, error_paths)
        ]
        rel_by_id = {v[0]: rel for rel, v in existing.items()}
        for i in range(0, len(to_mark), _MISSING_CHUNK):
            chunk = to_mark[i : i + _MISSING_CHUNK]
            session.execute(update(Location).where(Location.id.in_(chunk)).values(missing=True))
            retire_members([rel_by_id[lid] for lid in chunk])
        stats.missing = len(to_mark)
        status = "ok"
    except RootUnavailable:
        status = "unavailable"
        raise
    finally:
        if status == "failed":
            session.rollback()
        run = session.get(ScanRun, run_id)
        run.status = status
        run.finished_at = datetime.now(timezone.utc)
        run.seen, run.new, run.changed = stats.seen, stats.new, stats.changed
        run.unchanged, run.missing, run.errors = stats.unchanged, stats.missing, stats.errors
        run.error_log = "\n".join(error_lines) or None
        root_row = session.get(SourceRoot, root_id)
        root_row.last_scan_at = run.finished_at
        root_row.last_scan_status = status
        session.commit()
    if progress:
        progress(stats)
    return stats
