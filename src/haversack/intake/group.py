"""Group a scope's indexed files into candidate Models, Variants and VariantFiles (spec 8.3).

Idempotent: a file already in any model stays where it is (so splits and merges survive a
re-group); new files join the candidate with their scope key, become one pending `add_files`
suggestion on an accepted model, or are left out for an ignored one. Writes are committed in
batches of whole models, so an interrupted run never leaves a half-built candidate. Each batch holds
SQLite's write lock (BEGIN IMMEDIATE, like an inbox action) and re-reads its models first, so an owner
action committed between batches (an accept, a merge) is seen; batches end after about a second, so
owner actions never wait long.
"""

import logging
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic, sleep

from sqlalchemy import false, func, or_, select
from sqlalchemy.orm import Session

from haversack.config import Config, InboxScope
from haversack.db.models import (
    Correction, InboxBatch, Location, Model, SourceRoot, Suggestion, Variant, VariantFile,
)
from haversack.intake.analyze import Analyzer, PathInfo, scope_root_part, scope_skip, split_scope_key
from haversack.intake.rules import RuleSet, active_rules
from haversack.intake.suggest import (
    NAME_SEGMENT, NAME_STEM, explain, infer_print_type, rule_labels, source_ids, suggest_for,
)
from haversack.intake.twins import TwinFile, infer_twin_support, twin_key
from haversack.sources.readonly import is_junk

logger = logging.getLogger("haversack.group")

GROUP_KINDS = ("mesh", "slicer_project", "sliced")  # images only feed thumbnails
HASH_KINDS = (*GROUP_KINDS, "image")  # scoped Locations that are always fully hashed
COMMIT_EVERY_MODELS = 100  # at most this many model keys per write batch ...
COMMIT_SECONDS = 1.0  # ... and a batch commits once it has held the write lock this long
BATCH_PAUSE_SECONDS = 0.1  # between batches the lock is left free, so a waiting owner action gets in
_IN_CHUNK = 500
_STATUS_ORDER = {"accepted": 0, "candidate": 1, "ignored": 2}


@dataclass
class GroupStats:
    candidates_new: int = 0
    candidates_updated: int = 0
    files_grouped: int = 0  # VariantFiles created
    add_file_suggestions: int = 0  # add_files suggestions created (an unchanged pending one is kept)
    skipped_leftover: int = 0  # leftover-area Locations whose File has a copy outside leftover areas
    skipped_unnamed: int = 0  # files whose path and name leave no usable model name


def _chunks(items: list, size: int = _IN_CHUNK):
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _under(column, prefix: str):
    """Index-friendly `column` is strictly below folder `prefix` ("/" < "0" in byte order)."""
    return (column > prefix + "/") & (column < prefix + "0")


def _scope_where(root_id: int, prefix: str):
    prefix = prefix.strip("/")
    clause = Location.root_id == root_id
    return clause & _under(Location.rel_path, prefix) if prefix else clause


def inbox_location_clause(session: Session, config: Config):
    """SQL clause matching the live groupable or image Locations of every inbox scope; None without scopes."""
    roots = {r.name: r.id for r in session.scalars(select(SourceRoot))}
    parts = [_scope_where(roots[s.root], s.prefix) for s in config.all_inbox_scopes() if s.root in roots]
    if not parts:
        return None
    return Location.missing.is_(False) & Location.kind.in_(HASH_KINDS) & or_(false(), *parts)


def _files_outside_leftover(session: Session, file_ids: set[int]) -> set[int]:
    found: set[int] = set()
    for chunk in _chunks(sorted(file_ids)):
        found.update(session.scalars(
            select(Location.file_id).distinct().where(
                Location.file_id.in_(chunk), Location.is_leftover.is_(False), Location.missing.is_(False)
            )
        ))
    return found


def _variant_key(info: PathInfo) -> tuple:
    t = info.tokens
    return (t.support, t.scale_mm, t.edition)


Members = list[tuple[Location, PathInfo]]
Inferred = dict[int, tuple[str, int, int]]  # location id -> (support, rule id, twin file id)
Infer = Callable[[Model | None, Members], Inferred]
TWIN_OPS = ("support_twin", "support_twin_mirror")


def _path_text(info: PathInfo) -> str:
    return " / ".join([*(s.raw for s in info.segs), info.filename])


def _pinned_print_type(model: Model | None) -> str | None:
    """The print type the owner settled: a pinned field, or the value an accepted model carries."""
    if model is None or model.print_type is None:
        return None
    if "print_type" in (model.pinned_fields or []) or model.status == "accepted":
        return model.print_type
    return None


def _model_skip(model: Model, loc: Location, roots: dict[int, str]) -> int:
    """Leading loose folders of `loc` that the scope prefix in the model's key covers (as `compute` does)."""
    root_part = split_scope_key(model.scope_key or "")[0]
    name = roots.get(loc.root_id, "")
    return scope_skip(root_part[len(name) + 1:] if root_part.startswith(name + "/") else "")


def _model_files(session: Session, model: Model | None, analyzer: Analyzer):
    """(VariantFile, Variant, Location, PathInfo) of the files already placed in `model`."""
    if model is None or model.id is None:
        return []
    rows = session.execute(
        select(VariantFile, Variant, Location)
        .join(Variant, Variant.id == VariantFile.variant_id)
        .join(Location, Location.id == VariantFile.location_id)
        .where(Variant.model_id == model.id)
        .order_by(Location.id)
    ).all()
    if not rows:
        return []
    roots = {r.id: r.name for r in session.scalars(select(SourceRoot))}
    return [(vf, v, loc, analyzer.analyze(loc, _model_skip(model, loc, roots))) for vf, v, loc in rows]


def _support_inference(
    session: Session, model: Model | None, members: Members, analyzer: Analyzer, rules: RuleSet,
    ids: dict[str, int],
) -> Inferred:
    """Support states for new `members` inferred from labelled twins in the model (twins.py).

    Files already in the model never move; they only serve as twins. One labelled by its name or by
    the owner (no recorded rule) counts; one labelled by a twin rule does not, so labels never chain.
    FDM models are skipped: a pinned fdm print type, or fdm inferred when none is pinned.
    """
    pinned = _pinned_print_type(model)
    if pinned == "fdm":
        return {}
    existing = _model_files(session, model, analyzer)
    if pinned is None:
        files = [(vf.format or loc.ext, v.support, _path_text(info)) for vf, v, loc, info in existing]
        files += [(info.tokens.format or loc.ext, info.tokens.support, _path_text(info)) for loc, info in members]
        if infer_print_type(files, rules, ids).value == "fdm":
            return {}
    twin_rules = {ids[op] for op in TWIN_OPS if op in ids}
    twins: list[TwinFile] = []
    file_of: dict[int, int] = {}  # ref -> file id; placed files use -VariantFile.id, members their location id
    for vf, v, loc, info in existing:
        file_of[-vf.id] = vf.file_id
        by_twin = vf.support_rule_id in twin_rules  # NULL (owner edit, older rows) is a source
        # a twin-labelled file is neither a source nor a target: it counts as unlabelled, as when all arrived at once
        twins.append(TwinFile(
            ref=-vf.id, file_id=vf.file_id, key=twin_key(info, loc.ext, rules),
            label=None if by_twin else (v.support if v.support != "unknown" else None),
            source=not by_twin,
        ))
    for loc, info in members:
        file_of[loc.id] = loc.file_id
        support = info.tokens.support
        twins.append(TwinFile(
            ref=loc.id, file_id=loc.file_id, key=twin_key(info, loc.ext, rules),
            label=support if support != "unknown" else None, source=True,
        ))
    member_refs = {loc.id for loc, _ in members}
    out: Inferred = {}
    for ref, hit in infer_twin_support(twins).items():
        rule_id = ids.get(hit.rule)
        if ref in member_refs and rule_id is not None:  # every recorded inference carries a rule id
            out[ref] = (hit.support, rule_id, file_of[hit.twin_ref])
    return out


def _placement(loc: Location, info: PathInfo, inferred: Inferred) -> tuple[tuple, int | None, int | None]:
    """A new member's variant key and its recorded support source (rule id, twin file id)."""
    hit = inferred.get(loc.id)
    if hit is None:
        return _variant_key(info), info.tokens.support_rule, None
    support, rule_id, twin_id = hit
    return (support, info.tokens.scale_mm, info.tokens.edition), rule_id, twin_id


def _attach(session: Session, model: Model, members: Members, stats: GroupStats, infer: Infer) -> None:
    inferred = infer(model, members)  # before the members are added, so they are not taken as placed files
    variants = {
        (v.support, v.scale_mm, v.edition or "full"): v
        for v in session.scalars(select(Variant).where(Variant.model_id == model.id).order_by(Variant.id))
    }
    for loc, info in members:
        key, rule_id, twin_id = _placement(loc, info, inferred)
        variant = variants.get(key)
        if variant is None:
            variant = variants[key] = Variant(model_id=model.id, support=key[0], scale_mm=key[1], edition=key[2])
            session.add(variant)
            session.flush()
        session.add(VariantFile(
            variant_id=variant.id, file_id=loc.file_id, part=info.tokens.part,
            format=info.tokens.format, location_id=loc.id, support_rule_id=rule_id, support_twin_id=twin_id,
        ))
        stats.files_grouped += 1
    session.flush()


def _add_files_value(model: Model, members: Members, infer: Infer) -> dict:
    inferred = infer(model, members)
    by_variant: dict[tuple, list[dict]] = defaultdict(list)
    for loc, info in members:
        key, rule_id, twin_id = _placement(loc, info, inferred)
        by_variant[key].append({
            "file_id": loc.file_id, "location_id": loc.id, "part": info.tokens.part, "format": info.tokens.format,
            "support_rule_id": rule_id, "support_twin_id": twin_id,
        })
    return {
        "file_ids": sorted(loc.file_id for loc, _ in members),
        "variants": [
            {"support": k[0], "scale_mm": k[1], "edition": k[2], "files": files}
            for k, files in sorted(by_variant.items(), key=lambda kv: (kv[0][0], kv[0][1] or 0, kv[0][2]))
        ],
    }


def _suggest_add_files(
    session: Session, model: Model, members: Members, rule_id: int | None, stats: GroupStats, infer: Infer,
) -> None:
    """One pending add_files suggestion for an accepted model, replacing a different pending one.

    A file set the owner already rejected for this model is not suggested again.
    """
    value = _add_files_value(model, members, infer)
    n = len(value["file_ids"])
    text = explain(
        f'Add {n} file{"s" if n != 1 else ""} to accepted model "{model.name}": same model name and prefix',
        rule_id, rule_labels(session, [rule_id]),
    )
    confidence = NAME_SEGMENT if any(info.name_index is not None for _, info in members) else NAME_STEM
    pending = session.scalars(
        select(Suggestion).where(
            Suggestion.model_id == model.id, Suggestion.field == "add_files", Suggestion.status == "pending"
        ).order_by(Suggestion.id)
    ).all()
    if len(pending) == 1 and (pending[0].value, pending[0].explanation) == (value, text):
        return
    for s in pending:
        s.status = "superseded"
    rejected = session.scalars(
        select(Suggestion.value).where(
            Suggestion.model_id == model.id, Suggestion.field == "add_files", Suggestion.status == "rejected"
        )
    ).all()
    if any(set((v or {}).get("file_ids", [])) == set(value["file_ids"]) for v in rejected):
        session.flush()
        return
    session.add(Suggestion(model_id=model.id, field="add_files", value=value, confidence=confidence,
                           rule_id=rule_id, explanation=text, status="pending"))
    stats.add_file_suggestions += 1
    session.flush()


def _supersede_stale_add_files(session: Session, root_part: str, fresh: set[int]) -> None:
    """Withdraw pending add_files of this scope's accepted models that got no files this run:
    their files have since been placed, vanished or moved to another key."""
    stale = session.scalars(
        select(Suggestion)
        .join(Model, Model.id == Suggestion.model_id)
        .where(
            Suggestion.field == "add_files",
            Suggestion.status == "pending",
            Model.scope_key > root_part + "|",
            Model.scope_key < root_part + "}",  # "}" sorts right after "|"
        )
    ).all()
    for s in stale:
        if s.model_id not in fresh:
            s.status = "superseded"


def merge_targets(session: Session) -> dict[int, int]:
    """Merged-away model id -> the model it was merged into, from merge Corrections not undone."""
    rows = session.execute(
        select(Correction.model_id, Correction.after)
        .join(InboxBatch, InboxBatch.id == Correction.batch_id)
        .where(Correction.action == "merge", Correction.model_id.is_not(None), InboxBatch.undone_at.is_(None))
        .order_by(Correction.id)
    )
    return {mid: after["into_id"] for mid, after in rows if isinstance(after, dict) and "into_id" in after}


def _write_lock(session: Session) -> None:
    """Take SQLite's write lock now (as `actions._begin` does), so what a batch reads stays current until
    it commits. Unlike `_begin` it keeps cached rows: the batch re-reads the models it needs itself."""
    session.flush()
    conn = session.connection()
    if not conn.connection.dbapi_connection.in_transaction:
        conn.exec_driver_sql("BEGIN IMMEDIATE")


def _placed_files(session: Session, file_ids: set[int]) -> set[int]:
    found: set[int] = set()
    for chunk in _chunks(sorted(file_ids)):
        found.update(session.scalars(select(VariantFile.file_id).distinct().where(VariantFile.file_id.in_(chunk))))
    return found


def _follow_merges(session: Session, model: Model, merges: dict[int, int]) -> Model:
    seen: set[int] = set()
    while model.status == "ignored" and model.id in merges and model.id not in seen:
        seen.add(model.id)
        into = session.get(Model, merges[model.id], populate_existing=True)
        if into is None:
            break
        model = into
    return model


def group_scope(
    session: Session, config: Config, scope: InboxScope, progress: Callable[[GroupStats], None] | None = None
) -> GroupStats:
    stats = GroupStats()
    root = session.scalars(select(SourceRoot).where(SourceRoot.name == scope.root)).one_or_none()
    if root is None:
        logger.warning("inbox scope %r: root not indexed yet", scope.root)
        return stats
    rules = active_rules(session)
    ids = source_ids(session, rules)
    add_files_rule = ids.get("add_files")
    prefix = scope.prefix.strip("/")
    root_part = scope_root_part(scope.root, prefix)
    live = (Location.root_id == root.id, Location.missing.is_(False), Location.kind.in_(GROUP_KINDS))
    in_scope = (_under(Location.rel_path, prefix),) if prefix else ()
    locs = session.scalars(
        select(Location).where(*live, *in_scope, Location.file_id.is_not(None)).order_by(Location.id)
    ).all()
    locs = [loc for loc in locs if not is_junk(loc.member_path or loc.rel_path)]  # defensive: never group litter
    unhashed = session.scalar(
        select(func.count()).select_from(Location).where(*live, *in_scope, Location.file_id.is_(None))
    )
    if unhashed:
        logger.info("inbox scope %s/%s: %d file(s) not hashed yet, left for a later run", scope.root, prefix, unhashed)

    # Leftover-area copies never seed a candidate when the content exists elsewhere (spec 8.3 step 6).
    elsewhere = _files_outside_leftover(session, {loc.file_id for loc in locs if loc.is_leftover})
    usable = []
    for loc in locs:
        if loc.is_leftover and loc.file_id in elsewhere:
            stats.skipped_leftover += 1
        else:
            usable.append(loc)

    # One placement per File: its best Location in the scope (step 7).
    best: dict[int, Location] = {}
    for loc in sorted(usable, key=lambda l: (l.is_leftover, -l.priority, l.id)):
        best.setdefault(loc.file_id, loc)
    placed = set(session.scalars(select(VariantFile.file_id).distinct()))

    archives = {
        a.id: a for a in session.scalars(select(Location).where(Location.root_id == root.id, Location.kind == "archive"))
    }
    analyzer = Analyzer(rules, lambda i: archives.get(i) or session.get(Location, i))
    skip = scope_skip(prefix)

    def infer(model: Model | None, members: Members) -> Inferred:
        return _support_inference(session, model, members, analyzer, rules, ids)

    groups: dict[str, list[tuple[Location, PathInfo]]] = defaultdict(list)
    for file_id, loc in best.items():
        if file_id in placed:
            continue
        info = analyzer.analyze(loc, skip)
        if not info.name_key:
            stats.skipped_unnamed += 1
            logger.info("inbox: no usable model name for %s %s", loc.rel_path, loc.member_path or "")
            continue
        groups[info.scope_key(root_part)].append((loc, info))

    keys = sorted(groups)
    fresh_add_files: set[int] = set()
    add_files: dict[int, tuple[Model, list[tuple[Location, PathInfo]]]] = {}  # accepted target -> new files
    i = 0
    while i < len(keys):
        _write_lock(session)
        chunk = keys[i : i + COMMIT_EVERY_MODELS]
        existing: dict[str, list[Model]] = defaultdict(list)
        for m in session.scalars(
            select(Model).where(Model.scope_key.in_(chunk)).order_by(Model.id).execution_options(populate_existing=True)
        ):
            existing[m.scope_key].append(m)
        # placed by an owner action (accept add files, split) since this run started
        taken = _placed_files(session, {loc.file_id for key in chunk for loc, _ in groups[key]})
        merges: dict[int, int] | None = None
        started = monotonic()
        for key in chunk:
            i += 1
            members = sorted((m for m in groups[key] if m[0].file_id not in taken), key=lambda m: m[0].id)
            if members:
                if merges is None and any(m.status == "ignored" for m in existing.get(key, [])):
                    merges = merge_targets(session)
                _place(session, key, members, existing.get(key, []), merges or {}, rules, add_files,
                       fresh_add_files, stats, infer, config)
            if monotonic() - started >= COMMIT_SECONDS:
                break
        session.commit()
        if progress is not None:
            progress(stats)
        if i < len(keys):  # without a pause the next BEGIN IMMEDIATE wins the lock again at once
            sleep(BATCH_PAUSE_SECONDS)

    _write_lock(session)
    taken = _placed_files(session, {loc.file_id for _, members in add_files.values() for loc, _ in members})
    for target, members in add_files.values():
        session.refresh(target)
        members = sorted((m for m in members if m[0].file_id not in taken), key=lambda m: m[0].id)
        if not members:
            fresh_add_files.discard(target.id)
        elif target.status == "accepted":
            _suggest_add_files(session, target, members, add_files_rule, stats, infer)
        elif target.status == "candidate":  # accepted no longer (an undo): its files join it as usual
            fresh_add_files.discard(target.id)
            _attach(session, target, members, stats, infer)
            suggest_for(session, target, rules, config)
            stats.candidates_updated += 1
        else:
            fresh_add_files.discard(target.id)
    _supersede_stale_add_files(session, root_part, fresh_add_files)
    session.commit()
    if progress is not None:
        progress(stats)
    return stats


def _place(
    session: Session, key: str, members: list[tuple[Location, PathInfo]], models: list[Model],
    merges: dict[int, int], rules, add_files: dict, fresh_add_files: set[int], stats: GroupStats, infer: Infer,
    config: Config,
) -> None:
    """Put one key's new files where they belong, by the (just re-read) status of its models."""
    models = sorted(models, key=lambda m: (_STATUS_ORDER.get(m.status, 9), m.id))
    target = models[0] if models else None
    if target is not None and target.status == "ignored":
        target = _follow_merges(session, target, merges)  # a merged-away model's files go to its target
    if target is None:
        first = next((info for _, info in members if info.name_index is not None), members[0][1])
        target = Model(name=first.name_display, status="candidate", scope_key=key, pinned_fields=[])
        session.add(target)
        session.flush()
        _attach(session, target, members, stats, infer)
        suggest_for(session, target, rules, config)
        stats.candidates_new += 1
    elif target.status == "accepted":
        add_files.setdefault(target.id, (target, []))[1].extend(members)  # one suggestion per model
        fresh_add_files.add(target.id)
    elif target.status == "candidate":
        _attach(session, target, members, stats, infer)
        suggest_for(session, target, rules, config)
        stats.candidates_updated += 1
    # an ignored model is left alone, and its new files stay out of the inbox


def group_all(session: Session, config: Config, progress: Callable[[dict], None] | None = None) -> dict:
    """Run every inbox scope; returns the summed stats plus a per-scope breakdown."""
    total = GroupStats()
    per_scope: list[dict] = []

    def summary(current: GroupStats | None = None) -> dict:
        out = {k: v + (getattr(current, k) if current else 0) for k, v in total.__dict__.items()}
        return {**out, "scopes": list(per_scope)}

    for scope in config.all_inbox_scopes():
        report = (lambda cur: progress(summary(cur))) if progress is not None else None
        s = group_scope(session, config, scope, progress=report)
        per_scope.append({"root": scope.root, "prefix": scope.prefix, **s.__dict__})
        for k, v in s.__dict__.items():
            setattr(total, k, getattr(total, k) + v)
    return summary()
