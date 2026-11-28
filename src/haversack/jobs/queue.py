"""SQLite-backed job queue: enqueue, claim, complete, fail, reset."""

import json
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from haversack.db.models import Job

ACTIVE = ("queued", "running")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _canon(payload: dict | None) -> str:
    return json.dumps(payload or {}, sort_keys=True)


def enqueue(session: Session, kind: str, payload: dict) -> Job:
    """Queue a job; an identical queued/running (kind, payload) job is returned instead."""
    wanted = _canon(payload)
    active = session.scalars(select(Job).where(Job.kind == kind, Job.status.in_(ACTIVE)).order_by(Job.id))
    for job in active:
        if _canon(job.payload) == wanted:
            return job
    job = Job(kind=kind, payload=payload, status="queued", attempts=0)
    session.add(job)
    session.commit()
    return job


def _oldest_queued(session: Session) -> Job | None:
    return session.scalars(select(Job).where(Job.status == "queued").order_by(Job.id).limit(1)).first()


def claim_next(session: Session) -> Job | None:
    """Atomically move the oldest queued job to running; None if empty or the claim was lost."""
    job = _oldest_queued(session)
    if job is None:
        return None
    result = session.execute(
        update(Job)
        .where(Job.id == job.id, Job.status == "queued")
        .values(status="running", started_at=_now(), attempts=Job.attempts + 1)
    )
    session.commit()
    if result.rowcount != 1:
        return None
    session.refresh(job)
    return job


def complete(session: Session, job: Job, progress: dict) -> None:
    job.status = "done"
    job.progress = progress
    job.error = None
    job.finished_at = _now()
    session.commit()


def fail(session: Session, job: Job, error: str) -> None:
    job.status = "failed"
    job.error = error
    job.finished_at = _now()
    session.commit()


def reset_stale(session: Session) -> int:
    """Put running jobs (left by a dead worker) back in the queue; returns the count."""
    result = session.execute(update(Job).where(Job.status == "running").values(status="queued"))
    session.commit()
    return result.rowcount
