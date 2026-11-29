"""Group a scope's indexed files into candidate Models, Variants and VariantFiles (spec 8.3).

Idempotent: a file already in any model stays where it is (so splits and merges survive a
re-group); new files join the candidate with their scope key, become one pending `add_files`
suggestion on an accepted model, or are left out for an ignored one. Writes are committed in
batches of whole models, so an interrupted run never leaves a half-built candidate.
"""

import logging
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from haversack.config import Config, InboxScope
from haversack.db.models import Location, Model, SourceRoot, Suggestion, Variant, VariantFile
from haversack.intake.analyze import Analyzer, PathInfo
from haversack.intake.rules import RuleSet, active_rules
from haversack.intake.suggest import NAME_SEGMENT, NAME_STEM, builtin_id, explain, rule_labels, suggest_for

logger = logging.getLogger("haversack.group")

GROUP_KINDS = ("mesh", "slicer_project", "sliced")  # images only feed thumbnails
COMMIT_EVERY_MODELS = 100
_IN_CHUNK = 500
_STATUS_ORDER = {"accepted": 0, "candidate": 1, "ignored": 2}


@dataclass
class GroupStats:
    candidates_new: int = 0
    candidates_updated: int = 0
    files_grouped: int = 0  # VariantFiles created
    add_file_suggestions: int = 0  # add_files suggestions created (an unchanged pending one is kept)
    skipped_leftover: int = 0  # leftover-area Locations whose File has a copy outside leftover areas


def _chunks(items: list, size: int = _IN_CHUNK):
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _under(column, prefix: str):
    """Index-friendly `column` is strictly below folder `prefix` ("/" < "0" in byte order)."""
    return (column > prefix + "/") & (column < prefix + "0")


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


def _attach(session: Session, model: Model, members: list[tuple[Location, PathInfo]], stats: GroupStats) -> None:
    variants = {
        (v.support, v.scale_mm, v.edition or "full"): v
        for v in session.scalars(select(Variant).where(Variant.model_id == model.id).order_by(Variant.id))
    }
    for loc, info in members:
        key = _variant_key(info)
        variant = variants.get(key)
        if variant is None:
            variant = variants[key] = Variant(model_id=model.id, support=key[0], scale_mm=key[1], edition=key[2])
            session.add(variant)
            session.flush()
        session.add(VariantFile(
            variant_id=variant.id, file_id=loc.file_id, part=info.tokens.part,
            format=info.tokens.format, location_id=loc.id,
        ))
        stats.files_grouped += 1
    session.flush()


def _add_files_value(members: list[tuple[Location, PathInfo]]) -> dict:
    by_variant: dict[tuple, list[dict]] = defaultdict(list)
    for loc, info in members:
        by_variant[_variant_key(info)].append(
            {"file_id": loc.file_id, "location_id": loc.id, "part": info.tokens.part, "format": info.tokens.format}
        )
    return {
        "file_ids": sorted(loc.file_id for loc, _ in members),
        "variants": [
            {"support": k[0], "scale_mm": k[1], "edition": k[2], "files": files}
            for k, files in sorted(by_variant.items(), key=lambda kv: (kv[0][0], kv[0][1] or 0, kv[0][2]))
        ],
    }


def _suggest_add_files(
    session: Session, model: Model, members: list[tuple[Location, PathInfo]], rules: RuleSet, stats: GroupStats
) -> None:
    """One pending add_files suggestion for an accepted model, replacing a different pending one."""
    value = _add_files_value(members)
    n = len(value["file_ids"])
    rule_id = builtin_id(rules, "add_files")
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
    session.add(Suggestion(model_id=model.id, field="add_files", value=value, confidence=confidence,
                           rule_id=rule_id, explanation=text, status="pending"))
    stats.add_file_suggestions += 1
    session.flush()


def group_scope(session: Session, config: Config, scope: InboxScope) -> GroupStats:
    stats = GroupStats()
    root = session.scalars(select(SourceRoot).where(SourceRoot.name == scope.root)).one_or_none()
    if root is None:
        logger.warning("inbox scope %r: root not indexed yet", scope.root)
        return stats
    rules = active_rules(session)
    prefix = scope.prefix.strip("/")
    live = (Location.root_id == root.id, Location.missing.is_(False), Location.kind.in_(GROUP_KINDS))
    in_scope = (_under(Location.rel_path, prefix),) if prefix else ()
    locs = session.scalars(
        select(Location).where(*live, *in_scope, Location.file_id.is_not(None)).order_by(Location.id)
    ).all()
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
    skip = len(prefix.split("/")) if prefix else 0
    groups: dict[str, list[tuple[Location, PathInfo]]] = defaultdict(list)
    for file_id, loc in best.items():
        if file_id in placed:
            continue
        info = analyzer.analyze(loc, skip)
        groups[info.scope_key(scope.root)].append((loc, info))

    keys = sorted(groups)
    existing: dict[str, list[Model]] = defaultdict(list)
    for chunk in _chunks(keys):
        for m in session.scalars(select(Model).where(Model.scope_key.in_(chunk)).order_by(Model.id)):
            existing[m.scope_key].append(m)

    for n, key in enumerate(keys, start=1):
        members = sorted(groups[key], key=lambda m: m[0].id)
        models = sorted(existing.get(key, []), key=lambda m: (_STATUS_ORDER.get(m.status, 9), m.id))
        target = models[0] if models else None
        if target is None:
            first = next((info for _, info in members if info.name_index is not None), members[0][1])
            target = Model(name=first.name_display, status="candidate", scope_key=key, pinned_fields=[])
            session.add(target)
            session.flush()
            _attach(session, target, members, stats)
            suggest_for(session, target, rules)
            stats.candidates_new += 1
        elif target.status == "accepted":
            _suggest_add_files(session, target, members, rules, stats)
        elif target.status == "candidate":
            _attach(session, target, members, stats)
            suggest_for(session, target, rules)
            stats.candidates_updated += 1
        # an ignored model is left alone, and its new files stay out of the inbox
        if n % COMMIT_EVERY_MODELS == 0:
            session.commit()
    session.commit()
    return stats


def group_all(session: Session, config: Config) -> dict:
    """Run every inbox scope; returns the summed stats plus a per-scope breakdown."""
    total = GroupStats()
    per_scope = []
    for scope in config.all_inbox_scopes():
        s = group_scope(session, config, scope)
        per_scope.append({"root": scope.root, "prefix": scope.prefix, **s.__dict__})
        for k, v in s.__dict__.items():
            setattr(total, k, getattr(total, k) + v)
    return {**total.__dict__, "scopes": per_scope}
