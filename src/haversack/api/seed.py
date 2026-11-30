"""Seed-screen API (curated import). Owner only: every route depends on `require_owner`; the cross-site
guard in GuardMiddleware covers the writes as it does for the inbox.

Each write runs in the request's session and commits once; a ValueError is a 422 and an unknown
proposal id a 404, with the session rolled back.
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from haversack.api import schemas
from haversack.api.auth import require_owner
from haversack.api.routes import SessionDep
from haversack.db.models import SeedProposal
from haversack.seed import store

router = APIRouter(prefix="/api/seed", dependencies=[Depends(require_owner)])


def _run(session: Session, fn, *args, **kwargs):
    try:
        result = fn(session, *args, **kwargs)
        session.commit()
    except store.NotFound as exc:
        session.rollback()
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        session.rollback()
        raise HTTPException(422, str(exc)) from None
    except Exception:
        session.rollback()
        raise
    return result


class _Folders:
    """Where folder rows show (computed once per request): grouped by the category they show under, a
    merged category's under its merge target, plus each folder's (shown-under id, re-map name)."""

    def __init__(self, session: Session):
        self.targets = store.folder_mapping(session)
        self.by_category = store.mapped_folders(session)


def _out(row: SeedProposal, folders: _Folders) -> schemas.SeedProposalOut:
    data = row.data or {}
    common = dict(
        id=row.id, kind=row.kind, key=row.key, name=row.name, role=row.role, parent_id=row.parent_id,
        status=row.status, merged_into_id=row.merged_into_id, applied_id=row.applied_id,
    )
    if row.kind == "folder":
        mapped_to, remap = folders.targets.get(row.id, (None, None))
        return schemas.SeedProposalOut(
            **common, folders=[], folder_count=0, files=int(data.get("files", 0)), spellings=[], examples=[],
            source=data.get("source"), pick=data.get("pick"), mapped_to=mapped_to, remap=remap)
    if row.kind == "category":
        kids = folders.by_category.get(row.id, [])
        paths = sorted(f.key for f in kids)
        return schemas.SeedProposalOut(
            **common, folders=paths, folder_count=len(paths),
            files=sum(int((f.data or {}).get("files", 0)) for f in kids), spellings=[],
            examples=list(data.get("examples", [])), source=data.get("source"), keywords=store.keywords(row))
    return schemas.SeedProposalOut(
        **common, folders=[], folder_count=int(data.get("folders", 0)), files=int(data.get("files", 0)),
        spellings=store.spellings(row), examples=list(data.get("examples", [])), source=data.get("source"))


@router.get("/proposals", response_model=list[schemas.SeedProposalOut])
def proposals(session: SessionDep, kind: Literal["category", "creator", "folder"] | None = None) -> list[schemas.SeedProposalOut]:
    q = select(SeedProposal).order_by(SeedProposal.kind, SeedProposal.key)
    if kind is not None:
        q = q.where(SeedProposal.kind == kind)
    folders = _Folders(session)
    return [_out(r, folders) for r in session.scalars(q)]


@router.post("/scan", response_model=schemas.SeedScanOut)
def scan(request: Request, session: SessionDep) -> dict:
    return _run(session, store.scan, request.app.state.config)


@router.patch("/proposals/{proposal_id}", response_model=schemas.SeedProposalOut)
def edit(proposal_id: int, body: schemas.SeedEditIn, session: SessionDep) -> schemas.SeedProposalOut:
    kwargs = body.model_dump(exclude_unset=True)
    row = _run(session, store.edit, proposal_id, **kwargs)
    return _out(row, _Folders(session))


@router.post("/categories", response_model=schemas.SeedProposalOut)
def add_category(body: schemas.SeedCategoryIn, session: SessionDep) -> schemas.SeedProposalOut:
    row = _run(session, store.add_category, body.name, body.parent_id)
    return _out(row, _Folders(session))


@router.post("/apply", response_model=schemas.SeedApplyOut)
def apply(session: SessionDep) -> dict:
    return _run(session, store.apply_confirmed)


@router.get("/report", response_model=schemas.SeedReportOut)
def report(request: Request, session: SessionDep) -> dict:
    return store.report(session, request.app.state.config)
