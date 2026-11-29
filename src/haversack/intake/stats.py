"""Accept/fix statistics of the review inbox: how often the suggestions were right as they stood.

A model counts as accepted "as is" unless a set_field, merge or split Correction (of a batch not
undone) precedes its acceptance; then it is accepted "fixed". Merge sources count as merged, not
ignored. `scope` limits everything to models whose scope key starts with "<scope>|"
(a root name, or "<root>/<prefix>").
"""

from dataclasses import asdict, dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from haversack.db.models import Correction, InboxBatch, Model, Variant, VariantFile
from haversack.intake.actions import FIX_ACTIONS


@dataclass
class InboxStats:
    candidates: int = 0
    accepted_as_is: int = 0
    accepted_fixed: int = 0
    fixed_by_field: dict[str, int] = field(default_factory=dict)
    merged: int = 0
    split: int = 0
    ignored: int = 0
    pending: int = 0
    files_in_accepted: int = 0
    accept_rate: float | None = None
    fix_rate: float | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def _in_scope(scope: str | None):
    if scope is None:
        return ()
    return (Model.scope_key > scope + "|", Model.scope_key < scope + "}")  # "}" sorts right after "|"


def inbox_stats(session: Session, scope: str | None = None) -> InboxStats:
    models = {m.id: m.status for m in session.execute(select(Model.id, Model.status).where(*_in_scope(scope)))}
    corrections = session.scalars(
        select(Correction)
        .join(InboxBatch, InboxBatch.id == Correction.batch_id)
        .where(InboxBatch.undone_at.is_(None), Correction.model_id.is_not(None))
        .order_by(Correction.id)
    ).all()
    by_model: dict[int, list[Correction]] = {}
    for c in corrections:
        if c.model_id in models:
            by_model.setdefault(c.model_id, []).append(c)

    stats = InboxStats(candidates=len(models))
    merged_sources = set()
    split_new = set()
    for model_id, cs in by_model.items():
        for c in cs:
            after = c.after if isinstance(c.after, dict) else {}
            if c.action == "merge" and "into_id" in after:
                merged_sources.add(model_id)
            if c.action == "split" and "from_id" in after:
                split_new.add(model_id)
    stats.merged = len(merged_sources)
    stats.split = len(split_new)

    fixed_by_field: dict[str, int] = {}
    for model_id, status in models.items():
        if status == "candidate":
            stats.pending += 1
        elif status == "ignored":
            if model_id not in merged_sources:
                stats.ignored += 1
        elif status == "accepted":
            cs = by_model.get(model_id, [])
            accepted_at = max(
                (c.id for c in cs if c.action == "accept" and c.field is None
                 and isinstance(c.after, dict) and c.after.get("status") == "accepted"),
                default=None,
            )
            fixes = [c for c in cs if c.action in FIX_ACTIONS and (accepted_at is None or c.id < accepted_at)]
            if not fixes:
                stats.accepted_as_is += 1
                continue
            stats.accepted_fixed += 1
            for key in {c.field if c.action == "set_field" else c.action for c in fixes}:
                fixed_by_field[key] = fixed_by_field.get(key, 0) + 1
    stats.fixed_by_field = dict(sorted(fixed_by_field.items()))

    accepted_ids = [i for i, s in models.items() if s == "accepted"]
    if accepted_ids:
        stats.files_in_accepted = session.scalar(
            select(func.count())
            .select_from(VariantFile)
            .join(Variant, Variant.id == VariantFile.variant_id)
            .join(Model, Model.id == Variant.model_id)
            .where(Model.status == "accepted", *_in_scope(scope))
        ) or 0
    decided = stats.accepted_as_is + stats.accepted_fixed
    if decided:
        stats.accept_rate = round(stats.accepted_as_is / decided, 4)
        stats.fix_rate = round(stats.accepted_fixed / decided, 4)
    return stats
