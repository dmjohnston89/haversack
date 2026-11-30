"""Review-inbox actions (spec 8.5): accept, set field, merge, split, ignore, add files (accept or
dismiss), learn, undo.

Every action writes its Corrections under one InboxBatch whose snapshot holds the rows the action
touched as they were before it; `undo_last` restores that snapshot exactly (ids included). Nothing
here commits: the caller commits on success or rolls back, so an action is all or nothing.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.orm import Session

from haversack.config import Config
from haversack.db.models import (
    Category,
    Correction,
    Creator,
    CreatorAlias,
    InboxBatch,
    Location,
    Model,
    ModelCategory,
    Release,
    SUPPORT_STATES,
    Rule,
    SourceRoot,
    Suggestion,
    Variant,
    VariantFile,
    utcnow,
)
from haversack.db.types import UTCDateTime
from haversack.intake.analyze import Analyzer, scope_skip, split_scope_key
from haversack.intake.normalize import make_key
from haversack.intake.rules import active_rules
from haversack.intake.suggest import json_key, plan_suggestions, suggest_for

SETTABLE_FIELDS = ("name", "creator", "release", "print_type", "purchased", "tags", "category")
PRINT_TYPES = ("resin", "fdm", "either")
SEGMENT_KINDS = ("noise", "bucket")
FIX_ACTIONS = ("set_field", "merge", "split", "set_support")
_ALL_TABLES = ("model", "variant", "variant_file", "suggestion", "model_category")
_TABLES = {
    "model": Model.__table__,
    "variant": Variant.__table__,
    "variant_file": VariantFile.__table__,
    "suggestion": Suggestion.__table__,
    "model_category": ModelCategory.__table__,  # no id column: restored wholesale per model
}
_CHUNK = 500


class ActionError(Exception):
    """An action that cannot run as asked; `status` is the HTTP status the API answers with."""

    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class NotFound(ActionError):
    def __init__(self, message: str):
        super().__init__(message, 404)


class Invalid(ActionError):
    def __init__(self, message: str):
        super().__init__(message, 422)


@dataclass(frozen=True)
class LearnResult:
    batch_id: int
    rule_id: int
    affected: int


def _chunks(items, size: int = _CHUNK):
    items = sorted(items)
    for i in range(0, len(items), size):
        yield items[i : i + size]


# --- snapshots -----------------------------------------------------------------------------------


def _encode(table, row) -> dict:
    out = {}
    for col in table.columns:
        value = row._mapping[col]
        out[col.name] = value.isoformat() if isinstance(value, datetime) else value
    return out


def _decode(table, row: dict) -> dict:
    out = dict(row)
    for col in table.columns:
        if isinstance(col.type, UTCDateTime) and isinstance(out.get(col.name), str):
            out[col.name] = datetime.fromisoformat(out[col.name])
    return out


def _scope_rows(session: Session, name: str, model_ids) -> list:
    table = _TABLES[name]
    rows = []
    for chunk in _chunks(model_ids):
        if name == "model":
            stmt = select(table).where(table.c.id.in_(chunk))
        elif name == "variant_file":
            stmt = select(table).join(Variant.__table__, Variant.__table__.c.id == table.c.variant_id).where(
                Variant.__table__.c.model_id.in_(chunk)
            )
        else:
            stmt = select(table).where(table.c.model_id.in_(chunk))
        order = (table.c.id,) if "id" in table.c else tuple(table.primary_key.columns)
        rows.extend(session.execute(stmt.order_by(*order)).all())
    return rows


def dump_models(session: Session, model_ids, tables=_ALL_TABLES) -> dict[str, list[dict]]:
    """The rows of `tables` belonging to `model_ids`, JSON-ready."""
    session.flush()
    return {name: [_encode(_TABLES[name], r) for r in _scope_rows(session, name, model_ids)] for name in tables}


def _upsert(session: Session, table, rows: list[dict]) -> None:
    for row in rows:
        values = _decode(table, row)
        done = session.execute(update(table).where(table.c.id == values["id"]).values(**values)).rowcount
        if not done:
            session.execute(insert(table).values(**values))


def _delete_ids(session: Session, table, ids) -> None:
    for chunk in _chunks(ids):
        session.execute(delete(table).where(table.c.id.in_(chunk)))


def _restore(session: Session, snap: dict) -> None:
    rows = snap["rows"]
    tables = snap["tables"]
    created = snap.get("created", {})
    scope = set(snap["models"]) | set(created.get("model", []))
    session.flush()
    current = {name: {r._mapping["id"] for r in _scope_rows(session, name, scope)}
               for name in tables if "id" in _TABLES[name].c}
    if "variant_file" in tables:  # file membership is rebuilt wholesale; nothing references it
        _delete_ids(session, _TABLES["variant_file"], current["variant_file"])
    if "model" in tables:
        _upsert(session, _TABLES["model"], rows["model"])
    if "variant" in tables:
        _upsert(session, _TABLES["variant"], rows["variant"])
        _delete_ids(session, _TABLES["variant"], current["variant"] - {r["id"] for r in rows["variant"]})
    if "variant_file" in tables:
        for row in rows["variant_file"]:
            session.execute(insert(_TABLES["variant_file"]).values(**_decode(_TABLES["variant_file"], row)))
    if "suggestion" in tables:
        _upsert(session, _TABLES["suggestion"], rows["suggestion"])
        _delete_ids(session, _TABLES["suggestion"], current["suggestion"] - {r["id"] for r in rows["suggestion"]})
    if "model_category" in tables:  # snapshots older than categories have none and leave them alone
        table = _TABLES["model_category"]
        for chunk in _chunks(scope):
            session.execute(delete(table).where(table.c.model_id.in_(chunk)))
        alive = set(session.scalars(select(Category.id)))  # a seed re-apply may have deleted some since
        for row in rows["model_category"]:
            if row["category_id"] in alive:
                session.execute(insert(table).values(**_decode(table, row)))
    _delete_ids(session, Model.__table__, set(created.get("model", [])) - set(snap["models"]))
    _delete_ids(session, CreatorAlias.__table__, created.get("creator_alias", []))
    rule_ids = created.get("rule", [])
    for chunk in _chunks(rule_ids):  # suggestions made after the batch (e.g. by a regroup) lose the rule
        session.execute(update(Suggestion.__table__).where(Suggestion.__table__.c.rule_id.in_(chunk)).values(rule_id=None))
    _delete_ids(session, Rule.__table__, rule_ids)
    for chunk in _chunks(created.get("disabled_rule", [])):  # rules a newer correction switched off
        session.execute(update(Rule.__table__).where(Rule.__table__.c.id.in_(chunk)).values(enabled=True))
    _upsert(session, CreatorAlias.__table__, created.get("deleted_creator_alias", []))
    for release_id in created.get("release", []):
        if not session.scalar(select(func.count()).select_from(Model).where(Model.release_id == release_id)):
            _delete_ids(session, Release.__table__, [release_id])
    for creator_id in created.get("creator", []):
        used = session.scalar(select(func.count()).select_from(Model).where(Model.creator_id == creator_id))
        used = used or session.scalar(
            select(func.count()).select_from(Release).where(Release.creator_id == creator_id)
        )
        if not used:
            _delete_ids(session, Creator.__table__, [creator_id])


class _Batch:
    """Collects one action's snapshot, created rows and Corrections."""

    def __init__(self, session: Session, action: str, model_ids, tables=_ALL_TABLES):
        self.session = session
        self.action = action
        self.models = sorted(set(model_ids))
        self.tables = tuple(tables)
        self.rows = dump_models(session, self.models, self.tables)
        self.created: dict[str, list[int]] = {}
        self.corrections: list[Correction] = []

    def note_created(self, kind: str, row_id: int) -> None:
        self.created.setdefault(kind, []).append(row_id)

    def note_disabled(self, rule: Rule) -> None:
        rule.enabled = False
        self.created.setdefault("disabled_rule", []).append(rule.id)

    def note_deleted_alias(self, alias: CreatorAlias) -> None:
        self.created.setdefault("deleted_creator_alias", []).append(
            {c.name: getattr(alias, c.name) for c in CreatorAlias.__table__.columns})
        self.session.delete(alias)

    def correct(self, model_id: int | None, *, field: str | None = None, before=None, after=None,
                suggestion_id: int | None = None, rule_id: int | None = None) -> None:
        self.corrections.append(Correction(
            model_id=model_id, action=self.action, field=field, before=before, after=after,
            suggestion_id=suggestion_id, rule_id=rule_id,
        ))

    def creator(self, name: str) -> Creator:
        name = name.strip()
        if not name:
            raise Invalid("creator name is empty")
        found = self.session.scalars(
            select(Creator).where(func.lower(Creator.name) == name.lower()).order_by(Creator.id).limit(1)
        ).first()
        if found is None:
            found = Creator(name=name)
            self.session.add(found)
            self.session.flush()
            self.note_created("creator", found.id)
        return found

    def release(self, creator_id: int | None, title: str, date: str | None) -> Release:
        title = title.strip()
        if not title:
            raise Invalid("release title is empty")
        stmt = select(Release).where(func.lower(Release.title) == title.lower())
        stmt = stmt.where(Release.creator_id.is_(None) if creator_id is None else Release.creator_id == creator_id)
        stmt = stmt.where(Release.date_hint.is_(None) if date is None else Release.date_hint == date)
        found = self.session.scalars(stmt.order_by(Release.id).limit(1)).first()
        if found is None:
            found = Release(creator_id=creator_id, title=title, date_hint=date)
            self.session.add(found)
            self.session.flush()
            self.note_created("release", found.id)
        return found

    def finish(self, snapshot_models=None, rows=None) -> int:
        snapshot = {
            "models": self.models if snapshot_models is None else snapshot_models,
            "tables": list(self.tables),
            "rows": self.rows if rows is None else rows,
            "created": self.created,
        }
        batch = InboxBatch(action=self.action, snapshot=snapshot)
        self.session.add(batch)
        self.session.flush()
        for c in self.corrections:
            c.batch_id = batch.id
            self.session.add(c)
        self.session.flush()
        return batch.id


# --- helpers -------------------------------------------------------------------------------------


def _begin(session: Session) -> None:
    """Take SQLite's write lock now and drop cached rows, so validation, the snapshot and the writes
    of one action all see the same, current state (another tab or the worker waits until commit).

    pysqlite only opens a transaction before its first write; an already open one has written,
    so it holds the write lock already.
    """
    session.flush()
    conn = session.connection()
    if not conn.connection.dbapi_connection.in_transaction:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    session.expire_all()


def _models(session: Session, ids, statuses: tuple[str, ...] | None = ("candidate",)) -> list[Model]:
    ids = list(dict.fromkeys(int(i) for i in ids))
    if not ids:
        raise Invalid("no model ids given")
    found = {m.id: m for chunk in _chunks(ids) for m in session.scalars(select(Model).where(Model.id.in_(chunk)))}
    missing = [i for i in ids if i not in found]
    if missing:
        raise NotFound(f"unknown model id(s): {missing}")
    if statuses is not None:
        bad = [i for i in ids if found[i].status not in statuses]
        if bad:
            raise ActionError(f"model(s) {bad} are not {' or '.join(statuses)}")
    return [found[i] for i in ids]


def _pending(session: Session, model_id: int, fields=None) -> list[Suggestion]:
    stmt = select(Suggestion).where(Suggestion.model_id == model_id, Suggestion.status == "pending")
    if fields is not None:
        stmt = stmt.where(Suggestion.field.in_(fields))
    return list(session.scalars(stmt.order_by(Suggestion.id)))


def _field_value(session: Session, model: Model, name: str):
    """A model field as a plain value (creator and release by name/title) for Corrections."""
    if name == "creator":
        c = session.get(Creator, model.creator_id) if model.creator_id else None
        return c.name if c else None
    if name == "release":
        r = session.get(Release, model.release_id) if model.release_id else None
        return {"title": r.title, "date": r.date_hint} if r else None
    if name == "tags":
        return model_tags(session, model.id)
    if name == "thumbnail":
        return model.thumbnail_file_id
    if name == "category":
        return model_categories(session, model.id)
    return getattr(model, name)


def model_categories(session: Session, model_id: int) -> list[int]:
    """The ids of the categories the model is in, sorted."""
    return sorted(session.scalars(select(ModelCategory.category_id).where(ModelCategory.model_id == model_id)))


def model_tags(session: Session, model_id: int) -> list[str]:
    """Tags the owner set (stored as the model's accepted `tags` suggestion; no tag table yet)."""
    s = session.scalars(
        select(Suggestion)
        .where(Suggestion.model_id == model_id, Suggestion.field == "tags", Suggestion.status == "accepted")
        .order_by(Suggestion.id.desc())
        .limit(1)
    ).first()
    return list(s.value or []) if s is not None else []


def _apply(b: _Batch, model: Model, name: str, value) -> None:
    session = b.session
    if name == "name":
        if not isinstance(value, str) or not value.strip():
            raise Invalid("name must be a non-empty string")
        model.name = value.strip()
    elif name == "creator":
        if value is None:
            model.creator_id = None
        elif isinstance(value, str):
            model.creator_id = b.creator(value).id
        else:
            raise Invalid("creator must be a name or null")
    elif name == "release":
        if value is None:
            model.release_id = None
            return
        if isinstance(value, str):
            value = {"title": value, "date": None}
        if not isinstance(value, dict) or not isinstance(value.get("title"), str):
            raise Invalid('release must be a title or {"title": ..., "date": ...}')
        date = value.get("date")
        if date is not None and not isinstance(date, str):
            raise Invalid("release date must be a string")
        model.release_id = b.release(model.creator_id, value["title"], date).id
    elif name == "print_type":
        if value is not None and value not in PRINT_TYPES:
            raise Invalid(f"print_type must be one of {PRINT_TYPES} or null")
        model.print_type = value
    elif name == "purchased":
        if value is not None and not isinstance(value, bool):
            raise Invalid("purchased must be true, false or null")
        model.purchased = value
    elif name == "thumbnail":
        model.thumbnail_file_id = value if isinstance(value, int) else None
    elif name == "category":
        if not isinstance(value, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in value):
            raise Invalid("category must be a list of category ids")
        wanted = list(dict.fromkeys(value))
        known = set(session.scalars(select(Category.id).where(Category.id.in_(wanted)))) if wanted else set()
        unknown = [i for i in wanted if i not in known]
        if unknown:
            raise Invalid(f"unknown category id(s): {unknown}")
        links = session.scalars(select(ModelCategory).where(ModelCategory.model_id == model.id)).all()
        for link in links:
            if link.category_id not in known:
                session.delete(link)
        have = {link.category_id for link in links}
        for i in wanted:
            if i not in have:
                session.add(ModelCategory(model_id=model.id, category_id=i))
        session.flush()
    elif name == "tags":
        if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
            raise Invalid("tags must be a list of strings")
        tags = list(dict.fromkeys(t.strip() for t in value if t.strip()))
        for s in session.scalars(select(Suggestion).where(
            Suggestion.model_id == model.id, Suggestion.field == "tags", Suggestion.status == "accepted"
        )):
            s.status = "superseded"
        session.add(Suggestion(model_id=model.id, field="tags", value=tags, confidence=1.0,
                               explanation="Tags set by the owner", status="accepted"))
    else:
        raise Invalid(f"unknown field {name!r}")


def _pin(model: Model, name: str) -> None:
    if name not in (model.pinned_fields or []):
        model.pinned_fields = [*(model.pinned_fields or []), name]


def _resuggest(session: Session, model: Model, config: Config | None) -> None:
    if model.status == "candidate":
        suggest_for(session, model, active_rules(session), config)


def _owner_support(vf: VariantFile) -> None:
    """The owner set this file's support: no rule or twin decided it any more (it now counts as a source)."""
    vf.support_rule_id = None
    vf.support_twin_id = None


def _variant_for(session: Session, model_id: int, support: str, scale_mm, edition, cache: dict) -> Variant:
    """The model's variant for (support, scale, edition), matched as grouping does (no edition = "full");
    a new one keeps the edition exactly as given."""
    key = (support, scale_mm, edition or "full")
    if not cache.get("_loaded_" + str(model_id)):
        for v in session.scalars(select(Variant).where(Variant.model_id == model_id).order_by(Variant.id)):
            cache.setdefault((model_id, v.support, v.scale_mm, v.edition or "full"), v)
        cache["_loaded_" + str(model_id)] = True
    v = cache.get((model_id, *key))
    if v is None:
        v = Variant(model_id=model_id, support=support, scale_mm=scale_mm, edition=edition)
        session.add(v)
        session.flush()
        cache[(model_id, *key)] = v
    return v


# --- actions -------------------------------------------------------------------------------------


def accept(session: Session, ids) -> int:
    """Accept candidates: apply their pending suggestions of unpinned fields, then mark them accepted."""
    _begin(session)
    models = _models(session, ids)
    b = _Batch(session, "accept", [m.id for m in models])
    order = {"name": 0, "creator": 1, "release": 2, "category": 3}  # a release is looked up under its creator
    for model in models:
        pinned = set(model.pinned_fields or [])
        pending = _pending(session, model.id)
        for s in sorted(pending, key=lambda s: (order.get(s.field, 9), s.id)):
            if s.field in pinned or s.field == "add_files":
                continue
            before = _field_value(session, model, s.field)
            value = s.value
            if s.field == "category":  # categories withdrawn since the suggestion are left out
                value = [i for i in value or [] if isinstance(i, int) and session.get(Category, i) is not None]
                if not value:  # all withdrawn: nothing to accept, the model's links stay as they are
                    s.status = "superseded"
                    continue
            _apply(b, model, s.field, value)
            s.status = "accepted"
            b.correct(model.id, field=s.field, before=before, after=value, suggestion_id=s.id, rule_id=s.rule_id)
        model.status = "accepted"
        b.correct(model.id, before={"status": "candidate"}, after={"status": "accepted"})
    return b.finish()


def set_field(session: Session, ids, field_name: str, value, config: Config | None = None) -> int:
    """Set a field by hand on candidates or accepted models: it is pinned and its pending suggestion withdrawn."""
    _begin(session)
    if field_name not in SETTABLE_FIELDS:
        raise Invalid(f"field must be one of {SETTABLE_FIELDS}")
    models = _models(session, ids, ("candidate", "accepted"))
    b = _Batch(session, "set_field", [m.id for m in models])
    for model in models:
        before = _field_value(session, model, field_name)
        _apply(b, model, field_name, value)
        _pin(model, field_name)
        for s in _pending(session, model.id, [field_name]):
            s.status = "superseded"
        session.flush()
        b.correct(model.id, field=field_name, before=before, after=_field_value(session, model, field_name))
        _resuggest(session, model, config)  # confidence reflects the pinned field
    return b.finish()


def merge(session: Session, ids, into_id: int, config: Config | None = None) -> int:
    """Move the variants and files of candidates `ids` into model `into_id` (a candidate or accepted);
    the sources become ignored with a merge note."""
    _begin(session)
    into_id = int(into_id)
    sources = _models(session, [i for i in ids if int(i) != into_id])
    (target,) = _models(session, [into_id], ("candidate", "accepted"))
    b = _Batch(session, "merge", [*(m.id for m in sources), target.id])
    cache: dict = {}
    for src in sources:
        moved = 0
        for v in session.scalars(select(Variant).where(Variant.model_id == src.id).order_by(Variant.id)).all():
            dest = _variant_for(session, target.id, v.support, v.scale_mm, v.edition, cache)
            have = set(session.scalars(select(VariantFile.file_id).where(VariantFile.variant_id == dest.id)))
            for vf in session.scalars(select(VariantFile).where(VariantFile.variant_id == v.id)).all():
                if vf.file_id in have:
                    session.delete(vf)
                else:
                    vf.variant_id = dest.id
                    have.add(vf.file_id)
                    moved += 1
            session.flush()
            session.delete(v)
        for s in _pending(session, src.id):
            s.status = "superseded"
        note = f"Merged into model {target.id}"
        src.notes = f"{src.notes}\n{note}" if src.notes else note
        src.status = "ignored"
        session.flush()
        b.correct(src.id, before={"status": "candidate"}, after={"into_id": target.id, "files": moved})
    b.correct(target.id, after={"merged_ids": [m.id for m in sources]})
    _resuggest(session, target, config)
    return b.finish()


def set_support(session: Session, model_id: int, variant_id: int, support: str, config: Config | None = None) -> int:
    """Relabel one variant's support state. If the model already has a variant with that support
    (same scale and edition), the files join it and the relabelled variant goes away."""
    _begin(session)
    if support not in SUPPORT_STATES:
        raise Invalid(f"support must be one of {', '.join(SUPPORT_STATES)}")
    (model,) = _models(session, [model_id], ("candidate", "accepted"))
    variant = session.get(Variant, int(variant_id))
    if variant is None or variant.model_id != model.id:
        raise Invalid(f"variant {variant_id} is not in model {model.id}")
    before = variant.support
    b = _Batch(session, "set_support", [model.id])
    if support != before:
        others = [
            v for v in session.scalars(select(Variant).where(Variant.model_id == model.id).order_by(Variant.id))
            if v.id != variant.id and v.support == support and v.scale_mm == variant.scale_mm
            and (v.edition or "full") == (variant.edition or "full")
        ]
        if others:
            dest = others[0]
            have = set(session.scalars(select(VariantFile.file_id).where(VariantFile.variant_id == dest.id)))
            for vf in session.scalars(select(VariantFile).where(VariantFile.variant_id == variant.id)).all():
                if vf.file_id in have:
                    session.delete(vf)
                else:
                    vf.variant_id = dest.id
                    _owner_support(vf)
                    have.add(vf.file_id)
            session.flush()
            session.delete(variant)
        else:
            variant.support = support
            for vf in session.scalars(select(VariantFile).where(VariantFile.variant_id == variant.id)):
                _owner_support(vf)
        session.flush()
    b.correct(model.id, field="support", before={"variant_id": variant.id, "support": before},
              after={"support": support})
    _resuggest(session, model, config)
    return b.finish()


def set_file_support(session: Session, model_id: int, file_ids, support: str, config: Config | None = None) -> int:
    """Move single files of a model into its variant with `support` (same scale and edition as the
    variant each file comes from), creating that variant if needed; emptied variants go away."""
    _begin(session)
    if support not in SUPPORT_STATES:
        raise Invalid(f"support must be one of {', '.join(SUPPORT_STATES)}")
    (model,) = _models(session, [model_id], ("candidate", "accepted"))
    file_ids = {int(i) for i in file_ids or ()}
    if not file_ids:
        raise Invalid("set_support on files needs file_ids")
    variants = {v.id: v for v in session.scalars(
        select(Variant).where(Variant.model_id == model.id).order_by(Variant.id))}
    vfs = session.scalars(
        select(VariantFile).where(VariantFile.variant_id.in_(list(variants) or [-1])).order_by(VariantFile.id)
    ).all()
    missing = file_ids - {vf.file_id for vf in vfs}
    if missing:
        raise Invalid(f"file(s) {sorted(missing)} are not in model {model.id}")
    b = _Batch(session, "set_support", [model.id])
    cache: dict = {}
    moved = []
    for vf in vfs:
        src = variants[vf.variant_id]
        if vf.file_id not in file_ids or src.support == support:
            continue
        dest = _variant_for(session, model.id, support, src.scale_mm, src.edition, cache)
        have = set(session.scalars(select(VariantFile.file_id).where(VariantFile.variant_id == dest.id)))
        if vf.file_id in have:
            session.delete(vf)
        else:
            vf.variant_id = dest.id
            _owner_support(vf)
        moved.append(vf.file_id)
        session.flush()
    for v in variants.values():
        if not session.scalar(select(func.count()).select_from(VariantFile).where(VariantFile.variant_id == v.id)):
            session.delete(v)
    session.flush()
    b.correct(model.id, field="support", after={"support": support, "file_ids": sorted(moved)})
    _resuggest(session, model, config)
    return b.finish()


def split(
    session: Session, model_id: int, variant_ids=(), file_ids=(), config: Config | None = None
) -> tuple[int, int]:
    """Move whole variants and/or single files of a candidate into a new candidate.

    Returns (batch id, new model id).
    """
    _begin(session)
    (model,) = _models(session, [model_id])
    variant_ids = {int(i) for i in variant_ids or ()}
    file_ids = {int(i) for i in file_ids or ()}
    if not variant_ids and not file_ids:
        raise Invalid("split needs variant_ids or file_ids")
    variants = {v.id: v for v in session.scalars(select(Variant).where(Variant.model_id == model.id))}
    if variant_ids - set(variants):
        raise Invalid(f"variant(s) {sorted(variant_ids - set(variants))} are not in model {model.id}")
    vfs = session.scalars(
        select(VariantFile).where(VariantFile.variant_id.in_(list(variants) or [-1])).order_by(VariantFile.id)
    ).all()
    loose = [vf for vf in vfs if vf.file_id in file_ids and vf.variant_id not in variant_ids]
    if file_ids - {vf.file_id for vf in vfs}:
        raise Invalid(f"file(s) {sorted(file_ids - {vf.file_id for vf in vfs})} are not in model {model.id}")
    moving = {vf.id for vf in vfs if vf.variant_id in variant_ids} | {vf.id for vf in loose}
    if not moving:
        raise Invalid("the selection moves no files")
    if len(moving) == len(vfs):
        raise Invalid("a split must leave files in the original model")
    b = _Batch(session, "split", [model.id])
    new = Model(name=model.name, status="candidate", scope_key=model.scope_key, pinned_fields=[])
    session.add(new)
    session.flush()
    b.note_created("model", new.id)
    for vid in sorted(variant_ids):
        variants[vid].model_id = new.id
    cache: dict = {}
    for vf in loose:
        v = variants[vf.variant_id]
        vf.variant_id = _variant_for(session, new.id, v.support, v.scale_mm, v.edition, cache).id
    session.flush()
    for v in variants.values():
        if v.model_id == model.id and not session.scalar(
            select(func.count()).select_from(VariantFile).where(VariantFile.variant_id == v.id)
        ):
            session.delete(v)
    session.flush()
    after = {"new_model_id": new.id, "variant_ids": sorted(variant_ids), "file_ids": sorted(file_ids)}
    b.correct(model.id, after=after)
    b.correct(new.id, after={"from_id": model.id, **after})
    rules = active_rules(session)
    suggest_for(session, model, rules, config)
    suggest_for(session, new, rules, config)
    return b.finish(), new.id


def ignore(session: Session, ids) -> int:
    """Mark candidates as not a model."""
    _begin(session)
    models = _models(session, ids)
    b = _Batch(session, "ignore", [m.id for m in models])
    for model in models:
        model.status = "ignored"
        b.correct(model.id, before={"status": "candidate"}, after={"status": "ignored"})
    return b.finish()


def fill_thumbnails(session: Session, picks: dict[int, int]) -> tuple[int | None, int]:
    """Set the thumbnail of accepted models that have none, to the file picked for each (a 3MF with
    an embedded preview). Models with a thumbnail, and non-accepted ones, are left alone.
    Returns (batch id or None when nothing changed, models filled); undo clears them again."""
    _begin(session)
    ids = sorted(int(i) for i in picks)
    models = [m for chunk in _chunks(ids) for m in session.scalars(
        select(Model).where(Model.id.in_(chunk), Model.status == "accepted", Model.thumbnail_file_id.is_(None))
    )]
    if not models:
        return None, 0
    b = _Batch(session, "fill_thumbnail", [m.id for m in models], ("model",))
    for model in models:
        model.thumbnail_file_id = int(picks[model.id])
        b.correct(model.id, field="thumbnail", before=None, after=model.thumbnail_file_id)
    session.flush()
    return b.finish(), len(models)


def accept_add_files(session: Session, suggestion_id: int) -> int:
    """Attach a pending add_files suggestion's files to its accepted model, placed as suggested."""
    _begin(session)
    s = session.get(Suggestion, int(suggestion_id))
    if s is None or s.field != "add_files":
        raise NotFound(f"no add_files suggestion {suggestion_id}")
    if s.status != "pending":
        raise ActionError(f"suggestion {s.id} is {s.status}")
    (model,) = _models(session, [s.model_id], ("accepted",))
    b = _Batch(session, "accept_add_files", [model.id])
    wanted = [f["file_id"] for e in (s.value or {}).get("variants", []) for f in e.get("files", [])]
    placed = {
        fid for chunk in _chunks(set(wanted))
        for fid in session.scalars(select(VariantFile.file_id).where(VariantFile.file_id.in_(chunk)))
    }
    cache: dict = {}
    added = []
    for entry in (s.value or {}).get("variants", []):
        v = None
        for f in entry.get("files", []):
            if f["file_id"] in placed:
                continue  # placed elsewhere since the suggestion was made
            if v is None:
                v = _variant_for(session, model.id, entry.get("support", "unknown"), entry.get("scale_mm"),
                                 entry.get("edition"), cache)
            session.add(VariantFile(variant_id=v.id, file_id=f["file_id"], part=f.get("part"),
                                    format=f.get("format"), location_id=f.get("location_id"),
                                    support_rule_id=f.get("support_rule_id"),
                                    support_twin_id=f.get("support_twin_id")))
            placed.add(f["file_id"])
            added.append(f["file_id"])
    s.status = "accepted"
    session.flush()
    b.correct(model.id, field="add_files", after={"file_ids": added}, suggestion_id=s.id, rule_id=s.rule_id)
    return b.finish()


def reject_add_files(session: Session, suggestion_id: int) -> int:
    """Dismiss a pending add_files suggestion; group never suggests the same file set for that model again."""
    _begin(session)
    s = session.get(Suggestion, int(suggestion_id))
    if s is None or s.field != "add_files":
        raise NotFound(f"no add_files suggestion {suggestion_id}")
    if s.status != "pending":
        raise ActionError(f"suggestion {s.id} is {s.status}")
    b = _Batch(session, "reject_add_files", [s.model_id], ("suggestion",))
    s.status = "rejected"
    session.flush()
    b.correct(s.model_id, field="add_files", before={"status": "pending"},
              after={"status": "rejected", "file_ids": (s.value or {}).get("file_ids", [])},
              suggestion_id=s.id, rule_id=s.rule_id)
    return b.finish()


def undo_last(session: Session) -> int | None:
    """Restore the snapshot of the most recent batch not yet undone; returns its id, or None."""
    _begin(session)
    batch = session.scalars(
        select(InboxBatch).where(InboxBatch.undone_at.is_(None)).order_by(InboxBatch.id.desc()).limit(1)
    ).first()
    if batch is None:
        return None
    _restore(session, batch.snapshot or {"models": [], "tables": [], "rows": {}})
    batch.undone_at = utcnow()
    session.flush()
    session.expire_all()
    return batch.id


# --- learning ------------------------------------------------------------------------------------


def _segment_rule(segment_key: str, kind: str) -> Rule:
    key = make_key(segment_key or "")
    if not key:
        raise Invalid("segment_key is empty")
    if kind not in SEGMENT_KINDS:
        raise Invalid(f"kind must be one of {SEGMENT_KINDS}")
    return Rule(kind="noise_token", origin="correction", enabled=True,
                payload={"name": f"correction-{kind}-{key}", "match": "literal", "value": key, "role": kind})


def _alias_rule(segment_key: str, creator: str) -> Rule:
    key = make_key(segment_key or "")
    if not key:
        raise Invalid("segment_key is empty")
    if not isinstance(creator, str) or not creator.strip():
        raise Invalid("creator is empty")
    return Rule(kind="creator_alias", origin="correction", enabled=True,
                payload={"name": f"correction-alias-{key}", "pattern": key, "pattern_type": "exact",
                         "creator": creator.strip()})


def _candidates_with(session: Session, key: str) -> list[int]:
    """Pending candidates with a file whose path holds every word of segment key `key`: the only
    ones a rule for that segment can change (a cheap superset; re-running them settles it)."""
    path = func.lower(Location.rel_path + "/" + func.coalesce(Location.member_path, ""))
    return list(session.scalars(
        select(Model.id).distinct()
        .join(Variant, Variant.model_id == Model.id)
        .join(VariantFile, VariantFile.variant_id == Variant.id)
        .join(Location, Location.id == VariantFile.location_id)
        .where(Model.status == "candidate", *(path.contains(w, autoescape=True) for w in key.split()))
        .order_by(Model.id)
    ))


def _regroup_key(session: Session, model: Model, analyzer: Analyzer, roots: dict[int, str]) -> str | None:
    """The scope key the model's files get under the current rules, if they all agree on one."""
    if not model.scope_key:
        return None
    root_part = split_scope_key(model.scope_key)[0]
    keys = set()
    locs = session.scalars(
        select(Location)
        .join(VariantFile, VariantFile.location_id == Location.id)
        .join(Variant, Variant.id == VariantFile.variant_id)
        .where(Variant.model_id == model.id)
    ).all()
    for loc in locs:
        root = roots.get(loc.root_id, "")
        prefix = root_part[len(root) + 1:] if root_part.startswith(root + "/") else ""
        info = analyzer.analyze(loc, scope_skip(prefix))
        if not info.name_key:
            return None
        keys.add(info.scope_key(root_part))
    return keys.pop() if len(keys) == 1 else None


def _rekey(session: Session, model_ids: list[int], rules) -> Iterator[tuple[Model, str | None]]:
    """Each model with the new scope key its files now agree on (None: unchanged or no single key)."""
    roots = {r.id: r.name for r in session.scalars(select(SourceRoot))}
    analyzer = Analyzer(rules, lambda i: session.get(Location, i))
    for chunk in _chunks(model_ids):
        for model in session.scalars(select(Model).where(Model.id.in_(chunk)).order_by(Model.id)).all():
            key = _regroup_key(session, model, analyzer, roots)
            yield model, key if key is not None and key != model.scope_key else None


def _rerun(session: Session, model_ids: list[int], config: Config | None) -> None:
    """Re-key and re-suggest these pending candidates under the current rules. Learning never
    splits or merges candidates: a candidate whose files now disagree keeps its key."""
    rules = active_rules(session)
    for model, key in _rekey(session, model_ids, rules):
        if key is not None:
            model.scope_key = key
        suggest_for(session, model, rules, config)
    session.flush()


def _fingerprint(dump: dict[str, list[dict]]) -> dict[int, str]:
    """Per model: its row and pending suggestions, for spotting which models a rule changed."""
    per: dict[int, list] = {}
    for m in dump["model"]:
        per.setdefault(m["id"], []).append(
            ("m", m["name"], m["confidence"], m["scope_key"], m["status"], json_key(m["pinned_fields"]))
        )
    for s in dump["suggestion"]:
        if s["status"] == "pending":
            per.setdefault(s["model_id"], []).append(
                ("s", s["field"], json_key(s["value"]), s["confidence"], s["rule_id"], s["explanation"])
            )
    return {mid: json_key(sorted(json_key(list(r)) for r in rows)) for mid, rows in per.items()}


def _existing_segment_rule(session: Session, rule: Rule) -> Rule | None:
    for r in session.scalars(select(Rule).where(
        Rule.kind == "noise_token", Rule.origin == "correction", Rule.enabled.is_(True)
    ).order_by(Rule.id)):
        p = r.payload or {}
        if (p.get("value"), p.get("role")) == (rule.payload["value"], rule.payload["role"]):
            return r
    return None


def _existing_alias_rule(session: Session, rule: Rule) -> Rule | None:
    """The newest enabled correction alias for this segment, if it already names this creator
    (an older one that a newer correction overrides does not count)."""
    for r in session.scalars(select(Rule).where(
        Rule.kind == "creator_alias", Rule.origin == "correction", Rule.enabled.is_(True)
    ).order_by(Rule.id.desc())):
        p = r.payload or {}
        if p.get("pattern_type", "exact") == "exact" and make_key(p.get("pattern", "")) == rule.payload["pattern"]:
            return r if str(p.get("creator", "")).lower() == rule.payload["creator"].lower() else None
    return None


def _override_older(b: _Batch, key: str, keep: str) -> None:
    """The newest correction for a segment wins: switch off the enabled correction rules that say
    something else about the same segment key (a creator alias, or noise vs bucket), so an older
    one cannot keep outranking it. `keep` is "noise", "bucket" or "alias"; undo switches them back."""
    session = b.session
    for r in session.scalars(select(Rule).where(
        Rule.kind.in_(("creator_alias", "noise_token")), Rule.origin == "correction", Rule.enabled.is_(True)
    ).order_by(Rule.id)):
        p = r.payload or {}
        if r.kind == "creator_alias":
            hit = keep != "alias" and p.get("pattern_type", "exact") == "exact" and make_key(p.get("pattern", "")) == key
        else:
            hit = p.get("value") == key and p.get("role") != keep
        if hit:
            b.note_disabled(r)
    if keep != "alias":
        for alias in session.scalars(select(CreatorAlias).where(
            CreatorAlias.source == "correction", CreatorAlias.pattern_type == "exact", CreatorAlias.pattern == key
        ).order_by(CreatorAlias.id)):
            b.note_deleted_alias(alias)
    session.flush()


def _learn(session: Session, action: str, key: str, add, config: Config | None) -> LearnResult:
    _begin(session)
    ids = _candidates_with(session, key)
    b = _Batch(session, action, ids, ("model", "suggestion"))
    before = _fingerprint(b.rows)
    rule = add(b)
    _rerun(session, ids, config)
    after = _fingerprint(dump_models(session, ids, ("model", "suggestion")))
    changed = sorted(mid for mid in ids if before.get(mid) != after.get(mid))
    keep = set(changed)
    rows = {name: [r for r in b.rows[name] if (r["id"] if name == "model" else r["model_id"]) in keep]
            for name in b.rows}
    b.correct(None, field=action, after={"rule_id": rule.id, "affected": len(changed)}, rule_id=rule.id)
    return LearnResult(b.finish(snapshot_models=changed, rows=rows), rule.id, len(changed))


def learn_segment(session: Session, segment_key: str, kind: str, config: Config | None = None) -> LearnResult:
    """Mark a segment as noise or a bucket (a correction token rule), then re-run the pending
    candidates under that segment. An identical correction rule is reused, not duplicated."""
    rule = _segment_rule(segment_key, kind)

    def add(b: _Batch) -> Rule:
        _override_older(b, rule.payload["value"], kind)
        existing = _existing_segment_rule(session, rule)
        if existing is not None:
            return existing
        session.add(rule)
        session.flush()
        b.note_created("rule", rule.id)
        return rule

    return _learn(session, "learn_segment", rule.payload["value"], add, config)


def learn_alias(session: Session, segment_key: str, creator_name: str, config: Config | None = None) -> LearnResult:
    """Make a segment an alias of a creator (a correction CreatorAlias plus the creator_alias Rule
    grouping reads; corrections take precedence over seed and builtin aliases), then re-run the
    pending candidates under that segment. An alias already in force is reused."""
    rule = _alias_rule(segment_key, creator_name)

    def add(b: _Batch) -> Rule:
        _override_older(b, rule.payload["pattern"], "alias")
        creator = b.creator(rule.payload["creator"])
        rule.payload = {**rule.payload, "creator": creator.name}
        alias = session.scalars(select(CreatorAlias).where(
            CreatorAlias.creator_id == creator.id, CreatorAlias.pattern == rule.payload["pattern"],
            CreatorAlias.pattern_type == "exact",
        )).first()
        if alias is None:
            alias = CreatorAlias(creator_id=creator.id, pattern=rule.payload["pattern"], pattern_type="exact",
                                 source="correction")
            session.add(alias)
            session.flush()
            b.note_created("creator_alias", alias.id)
        existing = _existing_alias_rule(session, rule)
        if existing is not None:
            return existing
        session.add(rule)
        session.flush()
        b.note_created("rule", rule.id)
        return rule

    return _learn(session, "learn_alias", rule.payload["pattern"], add, config)


def preview_rule(session: Session, kind: str, payload: dict, config: Config | None = None) -> int:
    """How many pending candidates a rule would change. Read-only: nothing is written or locked.

    kind: "noise" or "bucket" (payload segment_key) or "alias" (payload segment_key, creator).
    """
    if kind == "alias":
        rule = _alias_rule(payload.get("segment_key", ""), payload.get("creator", ""))
        key = rule.payload["pattern"]
    else:
        rule = _segment_rule(payload.get("segment_key", ""), kind)
        key = rule.payload["value"]
    unsaved_id = (session.scalar(select(func.max(Rule.id))) or 0) + 1  # newest, as a saved one would be
    rules = active_rules(session, extra=((unsaved_id, rule.kind, rule.payload, "correction"),))
    n = 0
    with session.no_autoflush:
        for model, new_key in _rekey(session, _candidates_with(session, key), rules):
            probe = model
            if new_key is not None:  # a detached stand-in, so the real row is never touched
                probe = Model(id=model.id, name=model.name, status=model.status, confidence=model.confidence,
                              pinned_fields=list(model.pinned_fields or []), scope_key=new_key)
            plan = plan_suggestions(session, probe, rules, config)
            if new_key is not None or (plan is not None and plan.changes(model)):
                n += 1
    return n
