"""JSON API routes. The API only reads the index and enqueues jobs; the worker does the work."""

import io
from collections.abc import Iterator
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from haversack import __version__
from haversack.api import schemas
from haversack.api.auth import Identity, current_identity, require_owner
from haversack.db.models import Job, Location, SourceRoot
from haversack.dupes import report
from haversack.jobs.queue import enqueue

router = APIRouter(prefix="/api")
owner_only = [Depends(require_owner)]


def get_session(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]


@router.get("/health", response_model=schemas.Health)
def health() -> schemas.Health:
    return schemas.Health(status="ok", version=__version__)


@router.get("/me", response_model=schemas.MeOut)
def me(identity: Annotated[Identity, Depends(current_identity)]) -> schemas.MeOut:
    return schemas.MeOut(email=identity.email, role=identity.role)


@router.get("/roots", dependencies=owner_only, response_model=list[schemas.RootOut])
def roots(session: SessionDep) -> list[schemas.RootOut]:
    counts = {
        root_id: (live, missing, hashed)
        for root_id, live, missing, hashed in session.execute(
            select(
                Location.root_id,
                func.sum(case((Location.missing.is_(False), 1), else_=0)),
                func.sum(case((Location.missing.is_(True), 1), else_=0)),
                func.sum(case((Location.missing.is_(False) & Location.file_id.is_not(None), 1), else_=0)),
            ).group_by(Location.root_id)
        )
    }
    out = []
    for r in session.scalars(select(SourceRoot).order_by(SourceRoot.name)):
        live, missing, hashed = counts.get(r.id, (0, 0, 0))
        out.append(
            schemas.RootOut(
                name=r.name,
                kind=r.kind,
                priority=r.priority,
                enabled=r.enabled,
                last_scan_at=r.last_scan_at,
                last_scan_status=r.last_scan_status,
                location_count=live,
                missing_count=missing,
                hashed_count=hashed,
            )
        )
    return out


@router.post("/roots/{name}/scan", dependencies=owner_only, status_code=202, response_model=schemas.JobOut)
def scan_root_job(name: str, session: SessionDep) -> Job:
    root = session.scalars(select(SourceRoot).where(SourceRoot.name == name)).first()
    if root is None:
        raise HTTPException(404, f"unknown root {name!r}")
    if not root.enabled:
        raise HTTPException(409, f"root {name!r} is disabled")
    return enqueue(session, "scan", {"root": name})


@router.get("/jobs", dependencies=owner_only, response_model=list[schemas.JobOut])
def jobs(session: SessionDep, status: str | None = None) -> list[Job]:
    stmt = select(Job).order_by(Job.id.desc()).limit(50)
    if status is not None:
        stmt = stmt.where(Job.status == status)
    return list(session.scalars(stmt))


def _min_dup_size(request: Request) -> int:
    return request.app.state.config.min_dup_size


@router.get("/dupes/summary", dependencies=owner_only, response_model=schemas.DupSummaryOut)
def dupes_summary(request: Request, session: SessionDep) -> schemas.DupSummaryOut:
    s = report.summary(session, min_dup_size=_min_dup_size(request))
    return schemas.DupSummaryOut(
        groups=s.groups,
        files=s.files,
        extra_copies=s.extra_copies,
        wasted_bytes=s.wasted_bytes,
        by_root_combo=[
            schemas.RootCombo(combo=k, groups=g, wasted_bytes=w) for k, (g, w) in sorted(s.by_root_combo.items())
        ],
        leftover_only_extra_copies=s.leftover_only_extra_copies,
        unhashed_candidates=s.unhashed_candidates,
    )


@router.get("/dupes/groups", dependencies=owner_only, response_model=schemas.DupGroupPage)
def dupes_groups(
    request: Request,
    session: SessionDep,
    root: str | None = None,
    pair_a: str | None = None,
    pair_b: str | None = None,
    min_size: Annotated[int, Query(ge=0)] = 0,
    kind: str | None = None,
    sort: Literal["wasted", "size", "count"] = "wasted",
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> schemas.DupGroupPage:
    if (pair_a is None) != (pair_b is None):
        raise HTTPException(422, "pair_a and pair_b must be given together")
    total, groups = report.duplicate_groups(
        session,
        root=root,
        folder_pair=(pair_a, pair_b) if pair_a is not None and pair_b is not None else None,
        min_size=min_size,
        kind=kind,
        sort=sort,
        offset=offset,
        limit=limit,
        min_dup_size=_min_dup_size(request),
    )
    return schemas.DupGroupPage(total=total, items=[schemas.DupGroupOut.model_validate(g) for g in groups])


@router.get("/dupes/folder-pairs", dependencies=owner_only, response_model=list[schemas.FolderPairOut])
def dupes_folder_pairs(request: Request, session: SessionDep, limit: Annotated[int, Query(ge=1, le=500)] = 50):
    pairs = report.folder_pairs(session, limit, min_dup_size=_min_dup_size(request))
    return [schemas.FolderPairOut(a=a, b=b, groups=g, wasted_bytes=w) for a, b, g, w in pairs]


@router.get("/dupes/export.csv", dependencies=owner_only)
def dupes_export(request: Request, session: SessionDep) -> Response:
    buf = io.StringIO()
    report.export_csv(session, buf, min_dup_size=_min_dup_size(request))
    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="haversack-duplicates.csv"'},
    )
