"""Review-inbox API (spec 8.5). Owner only: every route depends on `require_owner`.

Each write action runs in the request's session and commits once; any error rolls it back,
so an action never leaves partial state.
"""

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import exists, func, or_, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from haversack.api import schemas
from haversack.api.auth import require_owner
from haversack.api.routes import SessionDep
from haversack.db.models import (
    Category, Creator, File, Job, Location, Model, ModelCategory, Release, SourceRoot, Suggestion, Variant,
    VariantFile,
)
from haversack.intake import actions, suggest
from haversack.intake.analyze import Analyzer, split_scope_key
from haversack.intake.previews import PREVIEW_EXTS, project_preview
from haversack.intake.rules import active_rules
from haversack.intake.stats import inbox_stats
from haversack.jobs.queue import enqueue
from haversack.seed.store import PATH_SEP
from haversack.sources.locate import file_paths
from haversack.sources.readonly import open_ro

router = APIRouter(prefix="/api", dependencies=[Depends(require_owner)])

IMAGE_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "bmp": "image/bmp",
}
_CHUNK = 64 * 1024
Sort = Literal["confidence_desc", "confidence_asc", "name", "files", "newest"]


def _run(session: Session, fn, *args, **kwargs):
    """Run one action and commit; roll back and answer with its status on any failure.

    A write lock that could not be had in time (the worker is in a group batch) is a 503 to retry.
    """
    try:
        result = fn(session, *args, **kwargs)
        session.commit()
    except actions.ActionError as exc:
        session.rollback()
        raise HTTPException(exc.status, str(exc)) from None
    except OperationalError as exc:
        session.rollback()
        text = str(exc.orig if exc.orig is not None else exc).lower()
        if "locked" in text or "busy" in text:
            raise HTTPException(503, "the database is busy, try again", headers={"Retry-After": "2"}) from None
        raise
    except Exception:
        session.rollback()
        raise
    return result


def _root_of(scope_key: str | None) -> str | None:
    if not scope_key:
        return None
    return split_scope_key(scope_key)[0].split("/", 1)[0]


def _under(column, prefix: str):
    return (column > prefix + "/") & (column < prefix + "0")


def _pending_value(session: Session, model_ids: list[int], field: str) -> dict[int, object]:
    if not model_ids:
        return {}
    rows = session.execute(
        select(Suggestion.model_id, Suggestion.value)
        .where(Suggestion.model_id.in_(model_ids), Suggestion.field == field, Suggestion.status == "pending")
        .order_by(Suggestion.id)
    )
    return {mid: value for mid, value in rows}


def _str_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _category_paths(session: Session) -> dict[int, tuple[str, str]]:
    """Every Category's (name, ` › `-joined path from the top)."""
    cats = {c.id: c for c in session.scalars(select(Category))}
    out: dict[int, tuple[str, str]] = {}
    for c in cats.values():
        names, seen, p = [c.name], {c.id}, cats.get(c.parent_id) if c.parent_id is not None else None
        while p is not None and p.id not in seen:
            seen.add(p.id)
            names.append(p.name)
            p = cats.get(p.parent_id) if p.parent_id is not None else None
        out[c.id] = (c.name, PATH_SEP.join(reversed(names)))
    return out


def _model_categories(session: Session, model_ids: list[int]) -> dict[int, list[int]]:
    out: dict[int, list[int]] = {}
    if model_ids:
        for mid, cid in session.execute(
            select(ModelCategory.model_id, ModelCategory.category_id).where(ModelCategory.model_id.in_(model_ids))
        ):
            out.setdefault(mid, []).append(cid)
    return out


def _folder(locs: list[Location]) -> str:
    dirs = [os.path.dirname(loc.rel_path) if loc.member_path is None else loc.rel_path for loc in locs]
    if not dirs:
        return ""
    common = os.path.commonprefix([d.split("/") for d in dirs])
    return "/".join(common)


@router.get("/inbox", response_model=schemas.InboxPage)
def inbox_list(
    session: SessionDep,
    status: Literal["candidate", "accepted", "ignored"] = "candidate",
    min_conf: float | None = None,
    max_conf: float | None = None,
    root: str | None = None,
    prefix: str | None = None,
    creator: str | None = None,
    q: str | None = None,
    sort: Sort = "confidence_desc",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
) -> schemas.InboxPage:
    where = [Model.status == status]
    if min_conf is not None:
        where.append(Model.confidence >= min_conf)
    if max_conf is not None:
        where.append(Model.confidence <= max_conf)
    if root:
        where.append(or_(
            (Model.scope_key > root + "|") & (Model.scope_key < root + "}"),
            _under(Model.scope_key, root),
        ))
    if prefix and prefix.strip("/"):
        p = prefix.strip("/")
        where.append(exists(
            select(VariantFile.id)
            .join(Variant, Variant.id == VariantFile.variant_id)
            .join(Location, Location.id == VariantFile.location_id)
            .where(Variant.model_id == Model.id, _under(Location.rel_path, p))
        ))
    if creator:
        c = creator.strip().lower()
        where.append(or_(
            exists(select(Creator.id).where(Creator.id == Model.creator_id, func.lower(Creator.name) == c)),
            exists(select(Suggestion.id).where(
                Suggestion.model_id == Model.id, Suggestion.field == "creator", Suggestion.status == "pending",
                func.lower(func.json_extract(Suggestion.value, "$")) == c,
            )),
        ))
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append(Model.name.ilike(f"%{escaped}%", escape="\\"))
    files = (
        select(func.count(VariantFile.id))
        .join(Variant, Variant.id == VariantFile.variant_id)
        .where(Variant.model_id == Model.id)
        .correlate(Model)
        .scalar_subquery()
    )
    order = {
        "confidence_desc": (Model.confidence.desc().nulls_last(), Model.id),
        "confidence_asc": (Model.confidence.asc().nulls_first(), Model.id),
        "name": (func.lower(Model.name), Model.id),
        "files": (files.desc(), Model.id),
        "newest": (Model.id.desc(),),
    }[sort]
    total = session.scalar(select(func.count()).select_from(Model).where(*where)) or 0
    models = session.scalars(
        select(Model).where(*where).order_by(*order).offset((page - 1) * page_size).limit(page_size)
    ).all()
    ids = [m.id for m in models]
    file_counts: dict[int, int] = {}
    chips: dict[int, list[schemas.VariantChip]] = {}
    locs: dict[int, list[Location]] = {}
    if ids:
        for v in session.scalars(
            select(Variant).where(Variant.model_id.in_(ids))
            .order_by(Variant.support, Variant.scale_mm.nulls_first(), Variant.edition.nulls_first(), Variant.id)
        ):
            chips.setdefault(v.model_id, []).append(
                schemas.VariantChip(support=v.support, scale_mm=v.scale_mm, edition=v.edition)
            )
        for mid, loc in session.execute(
            select(Variant.model_id, Location)
            .join(VariantFile, VariantFile.variant_id == Variant.id)
            .join(Location, Location.id == VariantFile.location_id, isouter=True)
            .where(Variant.model_id.in_(ids))
        ):
            file_counts[mid] = file_counts.get(mid, 0) + 1
            if loc is not None:
                locs.setdefault(mid, []).append(loc)
    creators = {c.id: c.name for c in session.scalars(
        select(Creator).where(Creator.id.in_({m.creator_id for m in models if m.creator_id}))
    )}
    pending_creator = _pending_value(session, ids, "creator")
    pending_thumb = _pending_value(session, ids, "thumbnail")
    pending_print = _pending_value(session, ids, "print_type")
    linked = _model_categories(session, ids)
    paths = _category_paths(session) if linked else {}
    items = []
    for m in models:
        thumb = m.thumbnail_file_id
        if thumb is None and isinstance(pending_thumb.get(m.id), int):
            thumb = pending_thumb[m.id]
        items.append(schemas.InboxRow(
            id=m.id, name=m.name, status=m.status,
            creator=creators.get(m.creator_id) if m.creator_id else pending_creator.get(m.id),
            files=file_counts.get(m.id, 0), variants=len(chips.get(m.id, [])), confidence=m.confidence,
            root=_root_of(m.scope_key), prefix=_folder(locs.get(m.id, [])), thumbnail_file_id=thumb,
            variant_chips=chips.get(m.id, []),
            print_type=m.print_type or _str_or_none(pending_print.get(m.id)),
            categories=sorted(paths[c][1] for c in linked.get(m.id, []) if c in paths),
        ))
    return schemas.InboxPage(total=total, page=page, page_size=page_size, items=items)


@router.get("/inbox/stats", response_model=schemas.InboxStatsOut)
def inbox_stats_route(session: SessionDep, scope: str | None = None) -> schemas.InboxStatsOut:
    return schemas.InboxStatsOut(**inbox_stats(session, scope).as_dict())


@router.get("/inbox/creators", response_model=list[schemas.CreatorOut])
def creators_list(session: SessionDep) -> list[schemas.CreatorOut]:
    """Every creator, by name, for matching what the owner types against existing records."""
    used = (
        select(Model.creator_id, func.count().label("n"))
        .where(Model.creator_id.is_not(None)).group_by(Model.creator_id).subquery()
    )
    rows = session.execute(
        select(Creator.id, Creator.name, func.coalesce(used.c.n, 0))
        .outerjoin(used, used.c.creator_id == Creator.id)
        .order_by(func.lower(Creator.name), Creator.id)
    ).all()
    return [schemas.CreatorOut(id=i, name=n, models=c) for i, n, c in rows]


@router.get("/inbox/categories", response_model=list[schemas.CategoryOut])
def categories_list(session: SessionDep) -> list[schemas.CategoryOut]:
    """Every category with its ` › `-joined path, ordered by path, for picking a model's categories."""
    rows = [schemas.CategoryOut(id=i, name=name, path=path) for i, (name, path) in _category_paths(session).items()]
    return sorted(rows, key=lambda c: (c.path.lower(), c.id))


@router.get("/inbox/add-files", response_model=list[schemas.AddFilesOut])
def pending_add_files(session: SessionDep) -> list[schemas.AddFilesOut]:
    rows = session.execute(
        select(Suggestion, Model.name)
        .join(Model, Model.id == Suggestion.model_id)
        .where(Suggestion.field == "add_files", Suggestion.status == "pending", Model.status == "accepted")
        .order_by(Suggestion.id)
    ).all()
    return [
        schemas.AddFilesOut(
            suggestion_id=s.id, model_id=s.model_id, model_name=name,
            files=len((s.value or {}).get("file_ids", [])), explanation=s.explanation,
        )
        for s, name in rows
    ]


@router.get("/inbox/learn/preview", response_model=schemas.PreviewOut)
def learn_preview(
    request: Request,
    session: SessionDep,
    type: Literal["segment", "alias"],
    segment_key: str,
    kind: Literal["noise", "bucket"] | None = None,
    creator: str | None = None,
) -> schemas.PreviewOut:
    rule_kind = "alias" if type == "alias" else kind
    if rule_kind is None:
        raise HTTPException(422, "a segment rule needs kind")
    try:
        n = actions.preview_rule(session, rule_kind, {"segment_key": segment_key, "creator": creator or ""},
                                 config=request.app.state.config)
    except actions.ActionError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return schemas.PreviewOut(affected=n)


def _twin_names(session: Session, file_ids: set[int]) -> dict[int, str]:
    """Base name of each twin file, from its first live location."""
    names: dict[int, str] = {}
    if not file_ids:
        return names
    locs = session.scalars(
        select(Location).where(Location.file_id.in_(file_ids), Location.missing.is_(False)).order_by(Location.id)
    )
    for loc in locs:
        names.setdefault(loc.file_id, (loc.member_path or loc.rel_path).rsplit("/", 1)[-1])
    return names


@router.get("/inbox/{model_id}", response_model=schemas.InboxDetail)
def inbox_detail(model_id: int, session: SessionDep) -> schemas.InboxDetail:
    model = session.get(Model, model_id)
    if model is None:
        raise HTTPException(404, f"no model {model_id}")
    roots = {r.id: r.name for r in session.scalars(select(SourceRoot))}
    rows = session.execute(
        select(Variant, VariantFile, Location, File)
        .join(VariantFile, VariantFile.variant_id == Variant.id, isouter=True)
        .join(Location, Location.id == VariantFile.location_id, isouter=True)
        .join(File, File.id == VariantFile.file_id, isouter=True)
        .where(Variant.model_id == model.id)
        .order_by(Variant.id, VariantFile.id)
    ).all()
    support_labels = suggest.rule_labels(session, {vf.support_rule_id for _, vf, _, _ in rows if vf})
    twin_names = _twin_names(session, {vf.support_twin_id for _, vf, _, _ in rows if vf and vf.support_twin_id})
    variants: dict[int, schemas.InboxVariantOut] = {}
    analyzer = Analyzer(active_rules(session), lambda i: session.get(Location, i))
    segments: dict[str, schemas.SegmentOut] = {}
    for v, vf, loc, f in rows:
        out = variants.get(v.id)
        if out is None:
            out = variants[v.id] = schemas.InboxVariantOut(
                id=v.id, support=v.support, scale_mm=v.scale_mm, edition=v.edition, files=[]
            )
        if vf is None:
            continue
        path = ""
        if loc is not None:
            path = f"{roots.get(loc.root_id, '?')}/{loc.rel_path}" + (f"/{loc.member_path}" if loc.member_path else "")
            for seg in analyzer.chain(loc)[0]:
                if seg.raw not in segments:
                    ids = list(dict.fromkeys([*seg.cls.fired, *seg.norm.fired]))
                    segments[seg.raw] = schemas.SegmentOut(
                        raw=seg.raw, display=seg.norm.display, key=seg.norm.key, kind=seg.cls.kind,
                        role=seg.role, rule_ids=ids,
                    )
        out.files.append(schemas.InboxFileOut(
            id=vf.id, file_id=vf.file_id, path=path, part=vf.part, format=vf.format, size=f.size if f else 0,
            support_rule=support_labels.get(vf.support_rule_id), support_twin=twin_names.get(vf.support_twin_id),
        ))
    creator = session.get(Creator, model.creator_id) if model.creator_id else None
    release = session.get(Release, model.release_id) if model.release_id else None
    suggestions = session.scalars(
        select(Suggestion).where(Suggestion.model_id == model.id).order_by(Suggestion.id)
    ).all()
    linked = _model_categories(session, [model.id]).get(model.id, [])
    paths = _category_paths(session) if linked else {}
    categories = sorted(
        (schemas.CategoryOut(id=c, name=paths[c][0], path=paths[c][1]) for c in linked if c in paths),
        key=lambda c: (c.path.lower(), c.id),
    )
    return schemas.InboxDetail(
        id=model.id, name=model.name, status=model.status, confidence=model.confidence,
        scope_key=model.scope_key, root=_root_of(model.scope_key),
        creator=creator.name if creator else None,
        release={"title": release.title, "date": release.date_hint} if release else None,
        print_type=model.print_type, purchased=model.purchased, tags=actions.model_tags(session, model.id),
        notes=model.notes, thumbnail_file_id=model.thumbnail_file_id, pinned_fields=list(model.pinned_fields or []),
        variants=list(variants.values()),
        suggestions=[schemas.SuggestionOut.model_validate(s) for s in suggestions],
        segments=list(segments.values()),
        categories=categories,
    )


@router.post("/inbox/actions", response_model=schemas.InboxActionOut)
def inbox_action(body: schemas.InboxActionIn, request: Request, session: SessionDep) -> schemas.InboxActionOut:
    config = request.app.state.config  # re-suggesting needs it for curated and purchased-scope suggestions
    if body.action == "accept":
        return schemas.InboxActionOut(batch_id=_run(session, actions.accept, body.ids))
    if body.action == "ignore":
        return schemas.InboxActionOut(batch_id=_run(session, actions.ignore, body.ids))
    if body.action == "set_field":
        if body.field is None:
            raise HTTPException(422, "set_field needs field")
        return schemas.InboxActionOut(batch_id=_run(session, actions.set_field, body.ids, body.field, body.value, config=config))
    if body.action == "merge":
        if body.into_id is None:
            raise HTTPException(422, "merge needs into_id")
        return schemas.InboxActionOut(batch_id=_run(session, actions.merge, body.ids, body.into_id, config=config))
    if body.action == "split":
        if len(body.ids) != 1:
            raise HTTPException(422, "split takes exactly one model id")
        batch_id, new_id = _run(session, actions.split, body.ids[0], variant_ids=body.variant_ids,
                                file_ids=body.file_ids, config=config)
        return schemas.InboxActionOut(batch_id=batch_id, model_id=new_id)
    if body.action == "set_support" and body.file_ids:
        if len(body.ids) != 1 or body.variant_ids or not isinstance(body.value, str):
            raise HTTPException(422, "set_support on files takes one model id, file ids and a support value")
        return schemas.InboxActionOut(
            batch_id=_run(session, actions.set_file_support, body.ids[0], body.file_ids, body.value, config=config))
    if body.action == "set_support":
        if len(body.ids) != 1 or len(body.variant_ids) != 1 or not isinstance(body.value, str):
            raise HTTPException(422, "set_support takes one model id, one variant id and a support value")
        return schemas.InboxActionOut(
            batch_id=_run(session, actions.set_support, body.ids[0], body.variant_ids[0], body.value, config=config))
    # accept_add_files / reject_add_files
    suggestion_id = body.suggestion_id if body.suggestion_id is not None else (body.ids[0] if body.ids else None)
    if suggestion_id is None:
        raise HTTPException(422, f"{body.action} needs suggestion_id")
    fn = actions.accept_add_files if body.action == "accept_add_files" else actions.reject_add_files
    return schemas.InboxActionOut(batch_id=_run(session, fn, suggestion_id))


@router.post("/inbox/undo", response_model=schemas.UndoOut)
def inbox_undo(session: SessionDep) -> schemas.UndoOut:
    return schemas.UndoOut(batch_id=_run(session, actions.undo_last))


@router.post("/inbox/learn", response_model=schemas.LearnOut)
def inbox_learn(body: schemas.LearnIn, request: Request, session: SessionDep) -> schemas.LearnOut:
    config = request.app.state.config
    if body.type == "segment":
        if body.kind is None:
            raise HTTPException(422, "a segment rule needs kind")
        result = _run(session, actions.learn_segment, body.segment_key, body.kind, config=config)
    else:
        if not body.creator:
            raise HTTPException(422, "an alias needs creator")
        result = _run(session, actions.learn_alias, body.segment_key, body.creator, config=config)
    return schemas.LearnOut(batch_id=result.batch_id, rule_id=result.rule_id, affected=result.affected)


@router.post("/inbox/regroup", status_code=202, response_model=schemas.JobOut)
def inbox_regroup(session: SessionDep) -> Job:
    return enqueue(session, "group", {})  # {} forces the scoped hash pass and a full regroup


# --- image bytes for thumbnails ------------------------------------------------------------------


def _stream(path: Path) -> Iterator[bytes]:
    with open_ro(path) as fh:
        while chunk := fh.read(_CHUNK):
            yield chunk


_IMAGE_HEADERS = {"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"}


@router.get("/files/{file_id}/content")
def file_content(file_id: int, request: Request, session: SessionDep) -> Response:
    """An image file's bytes, or for a 3MF or Lychee project the preview image stored inside it."""
    f = session.get(File, file_id)
    ext = (f.ext or "").lower() if f is not None else ""
    if f is not None and ext in PREVIEW_EXTS:
        for path in file_paths(session, request.app.state.config, f):
            try:
                with open_ro(path) as fh:
                    found = project_preview(fh, ext)
            except OSError:
                continue  # try another copy
            if found is not None:
                return Response(found[1], media_type=found[0], headers=_IMAGE_HEADERS)
            break  # every copy has the same bytes, so none has a preview
        raise HTTPException(404, "no preview in this project file")
    media = IMAGE_TYPES.get(ext)
    if f is None or f.kind != "image" or media is None:
        raise HTTPException(404, "no such image")
    for path in file_paths(session, request.app.state.config, f):
        return StreamingResponse(_stream(path), media_type=media, headers=_IMAGE_HEADERS)
    raise HTTPException(404, "image not available")
