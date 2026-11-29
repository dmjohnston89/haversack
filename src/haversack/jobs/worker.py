"""Low-priority background worker that runs queued jobs."""

import dataclasses
import logging
import os
import sys
import time
from collections.abc import Callable
from time import monotonic

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from haversack.archives.unpack import unpack_pending, unpack_wanted
from haversack.config import Config
from haversack.db.engine import init_db, session_factory
from haversack.db.models import Job, Location
from haversack.intake.group import group_all, inbox_location_clause
from haversack.jobs.queue import claim_next, complete, enqueue, fail, reset_stale
from haversack.scan.hasher import hash_pending
from haversack.scan.scanner import scan_root, sync_roots
from haversack.sources.readonly import RootUnavailable

logger = logging.getLogger("haversack.worker")

Handler = Callable[[Session, Config, dict, Callable[[dict], None]], dict]


def _scan(session: Session, config: Config, payload: dict, progress: Callable[[dict], None]) -> dict:
    sync_roots(session, config)
    stats = scan_root(session, config, payload["root"], progress=lambda s: progress(dataclasses.asdict(s)))
    # Also archives indexed before unpacking existed, and retryable failures: an unchanged rescan retries them.
    if stats.archives_touched or unpack_wanted(session, retry_failed=True):
        enqueue(session, "unpack", {})
    enqueue(session, "hash", {"mode": "candidates"})
    return dataclasses.asdict(stats)


def _unpack(session: Session, config: Config, payload: dict, progress: Callable[[dict], None]) -> dict:
    stats = unpack_pending(session, config, progress=lambda s: progress(dataclasses.asdict(s)))
    enqueue(session, "hash", {"mode": "candidates"})  # hash the new member Locations
    return dataclasses.asdict(stats)


def _hashed_in_scope(session: Session, clause) -> int:
    return session.scalar(select(func.count()).select_from(Location).where(clause, Location.file_id.is_not(None)))


def _hash(session: Session, config: Config, payload: dict, progress: Callable[[dict], None]) -> dict:
    # Library roots stay in the requested mode; inbox-scoped files are always fully hashed so they can be grouped.
    scoped = inbox_location_clause(session, config)
    before = _hashed_in_scope(session, scoped) if scoped is not None else 0
    stats = hash_pending(
        session, config, mode=payload.get("mode", "candidates"),
        progress=lambda s: progress(dataclasses.asdict(s)), full_where=scoped,
    )
    # Group only when this job hashed an in-scope Location; one queued group run covers them all.
    # (Not enqueue(): that would return a group job that is already running and miss these files.)
    if (
        scoped is not None
        and _hashed_in_scope(session, scoped) != before
        and session.scalar(select(Job.id).where(Job.kind == "group", Job.status == "queued").limit(1)) is None
    ):
        session.add(Job(kind="group", payload={"trigger": "hash"}, status="queued", attempts=0))
        session.commit()
    if unpack_wanted(session, retry_failed=False):  # e.g. archives indexed before unpacking existed
        enqueue(session, "unpack", {})
    return dataclasses.asdict(stats)


def _group(session: Session, config: Config, payload: dict, progress: Callable[[dict], None]) -> dict:
    """Group every inbox scope. A manual run (payload {}, also POST /api/inbox/regroup) first unpacks
    pending archives (retrying retryable failures) and fully hashes the scoped files; a run queued by a
    hash job ({"trigger": "hash"}) skips that, the hash job just did it."""
    if payload.get("trigger") != "hash":
        unpacked = unpack_pending(session, config)
        scoped = inbox_location_clause(session, config)
        if scoped is not None:
            hash_pending(session, config, mode="candidates", full_where=scoped)
        if unpacked.members:  # members outside the inbox scopes get their regular hash pass
            enqueue(session, "hash", {"mode": "candidates"})
    return group_all(session, config, progress=progress)


JOB_HANDLERS: dict[str, Handler] = {"scan": _scan, "hash": _hash, "unpack": _unpack, "group": _group}


def _lower_priority() -> None:
    try:
        if sys.platform == "win32":
            import psutil

            psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        else:
            os.nice(10)
    except Exception:
        logger.warning("could not lower worker priority", exc_info=True)


def _throttled_progress(session: Session, job: Job) -> Callable[[dict], None]:
    """Progress callback writing Job.progress at most once per second."""
    last = float("-inf")

    def report(data: dict) -> None:
        nonlocal last
        now = monotonic()
        if now - last < 1.0:
            return
        last = now
        job.progress = data
        session.commit()

    return report


def _run_job(session: Session, config: Config, job: Job) -> None:
    job_id, kind = job.id, job.kind
    logger.info("job %s (%s) started", job_id, kind)
    try:
        handler = JOB_HANDLERS.get(kind)
        if handler is None:
            raise ValueError(f"unknown job kind {kind!r}")
        result = handler(session, config, dict(job.payload or {}), _throttled_progress(session, job))
    except Exception as exc:
        session.rollback()
        if isinstance(exc, RootUnavailable):
            message = f"RootUnavailable: {exc.name}"
        else:
            message = f"{type(exc).__name__}: {exc}"
        logger.error("job %s (%s) failed: %s", job_id, kind, message)
        fail(session, session.get(Job, job_id), message)
        return
    complete(session, session.get(Job, job_id), result)
    logger.info("job %s (%s) done", job_id, kind)


def run_worker(config: Config, once: bool = False, poll_seconds: float = 2.0) -> None:
    """Run queued jobs. once=True drains the queue (including chained jobs) and returns."""
    _lower_priority()
    engine = init_db(config)
    try:
        with session_factory(engine)() as session:
            stale = reset_stale(session)
            if stale:
                logger.info("re-queued %d stale running job(s)", stale)
            try:
                while True:
                    try:
                        job = claim_next(session)
                        if job is not None:
                            _run_job(session, config, job)
                            continue
                    except OperationalError as exc:  # e.g. "database is locked": back off, keep running
                        session.rollback()
                        logger.warning("database busy, retrying: %s", exc)
                        time.sleep(poll_seconds)
                        continue
                    if once:
                        return
                    time.sleep(poll_seconds)
            except KeyboardInterrupt:
                session.rollback()
                logger.info("worker interrupted; exiting")
    finally:
        engine.dispose()
