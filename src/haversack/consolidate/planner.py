"""Consolidation planner: walks each configured source read-only and records what would be copied."""

import csv
import json
import os
import shutil
import zipfile
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from haversack.config import Config, ConsolidateSource
from haversack.db.models import ConsolidationItem, ConsolidationPlan
from haversack.consolidate.writer import plan_paths
from haversack.kinds import kind_for_ext
from haversack.sources.readonly import Entry, fs_path, iter_entries, open_ro

BATCH = 1000
MODEL_KINDS = frozenset({"mesh", "slicer_project", "sliced"})
CSV_COLUMNS = ["status", "root", "rel_path", "size", "kind", "dest_rel"]


@dataclass
class SourceSummary:
    root: str
    dest: str
    files: int = 0  # planned items
    bytes: int = 0  # planned bytes
    by_kind: dict[str, dict[str, int]] = field(default_factory=dict)  # kind -> {"files", "bytes"}
    excluded: int = 0
    review: int = 0
    skipped: dict[str, int] = field(default_factory=dict)  # known kinds not in the source's kinds
    walk_errors: int = 0
    dest_exists: int = 0


@dataclass
class PlanSummary:
    sources: list[SourceSummary] = field(default_factory=list)
    total_files: int = 0
    total_bytes: int = 0
    target_free_bytes: int | None = None


def _archive_status(entry: Entry) -> str:
    """Classify an archive in a check_archives source without extracting it."""
    if entry.ext != "zip":
        return "review"  # 7z / rar: cannot be listed
    try:
        with open_ro(entry.abs_path) as fh, zipfile.ZipFile(fh) as zf:
            for name in zf.namelist():
                if kind_for_ext(os.path.splitext(name)[1]) in MODEL_KINDS:
                    return "planned"
    except Exception:  # corrupt, encrypted or unreadable: leave it to the owner
        return "review"
    return "excluded"


def _plan_source(session: Session, config: Config, plan_id: int, src: ConsolidateSource) -> SourceSummary:
    assert config.consolidate is not None
    root = next((r for r in config.roots if r.name == src.root), None)
    if root is None:
        raise ValueError(f"unknown root {src.root!r}")
    target = config.consolidate.target
    summary = SourceSummary(root=src.root, dest=src.dest)
    errors = 0

    def on_error(_rel: str, _exc: Exception) -> None:
        nonlocal errors
        errors += 1

    pending: list[ConsolidationItem] = []
    for entry in iter_entries(replace(root, extensions=None), on_error):
        kind = kind_for_ext(entry.ext)
        if kind not in src.kinds:
            summary.skipped[kind] = summary.skipped.get(kind, 0) + 1
            continue
        status = _archive_status(entry) if kind == "archive" and src.check_archives else "planned"
        dest_rel = f"{src.dest}/{entry.rel_path}"
        if status == "planned":
            summary.files += 1
            summary.bytes += entry.size
            stat = summary.by_kind.setdefault(kind, {"files": 0, "bytes": 0})
            stat["files"] += 1
            stat["bytes"] += entry.size
            if os.path.exists(fs_path(target / dest_rel)):
                summary.dest_exists += 1
        elif status == "excluded":
            summary.excluded += 1
        else:
            summary.review += 1
        pending.append(ConsolidationItem(
            plan_id=plan_id, root=src.root, rel_path=entry.rel_path, size=entry.size,
            mtime_ns=entry.mtime_ns, kind=kind, dest_rel=dest_rel, status=status,
        ))
        if len(pending) >= BATCH:
            session.add_all(pending)
            session.flush()
            pending.clear()
    session.add_all(pending)
    session.commit()  # one transaction per source
    summary.walk_errors = errors
    return summary


def build_plan(session: Session, config: Config) -> int:
    """Create a draft plan from the configured sources; earlier drafts become superseded."""
    if config.consolidate is None:
        raise ValueError("no [consolidate] section in the config")
    cons = config.consolidate
    plan = ConsolidationPlan(
        created_at=datetime.now(timezone.utc), status="building", target=str(cons.target), summary="{}"
    )
    session.add(plan)
    session.commit()
    plan_id = plan.id
    try:
        summary = PlanSummary()
        for src in cons.sources:
            summary.sources.append(_plan_source(session, config, plan_id, src))
        summary.total_files = sum(s.files for s in summary.sources)
        summary.total_bytes = sum(s.bytes for s in summary.sources)
        try:
            summary.target_free_bytes = shutil.disk_usage(cons.target).free
        except OSError:
            summary.target_free_bytes = None
    except BaseException:
        # A source was unavailable (or the walk failed): leave no half plan behind.
        try:
            session.rollback()
            session.execute(delete(ConsolidationItem).where(ConsolidationItem.plan_id == plan_id))
            session.execute(delete(ConsolidationPlan).where(ConsolidationPlan.id == plan_id))
            session.commit()
        except Exception:
            pass  # never mask the original error; a leftover "building" plan is not approvable
        raise
    session.execute(
        update(ConsolidationPlan)
        .where(ConsolidationPlan.status == "draft", ConsolidationPlan.id != plan_id)
        .values(status="superseded")
    )
    built = session.get(ConsolidationPlan, plan_id)
    built.summary = json.dumps({**asdict(summary), "paths": plan_paths(config)})
    built.status = "draft"
    session.commit()
    return plan_id


def summarize(session: Session, plan_id: int) -> PlanSummary:
    plan = session.get(ConsolidationPlan, plan_id)
    if plan is None:
        raise ValueError(f"no plan {plan_id}")
    raw = json.loads(plan.summary)
    return PlanSummary(
        sources=[SourceSummary(**s) for s in raw.get("sources", [])],
        total_files=raw.get("total_files", 0),
        total_bytes=raw.get("total_bytes", 0),
        target_free_bytes=raw.get("target_free_bytes"),
    )


def _gb(n: int) -> str:
    return f"{n / 1024**3:.2f}"


def _render_summary(plan_id: int, plan: ConsolidationPlan, summary: PlanSummary) -> str:
    lines = [
        f"# Consolidation plan {plan_id}",
        "",
        f"Target: `{plan.target}`",
        f"Status: {plan.status}",
        "",
        "| Source | Dest | Files | GB | By kind | Excluded | Review | Skipped by kind | Dest exists | Walk errors |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in summary.sources:
        by_kind = ", ".join(f"{k}: {v['files']} ({_gb(v['bytes'])} GB)" for k, v in sorted(s.by_kind.items())) or "-"
        skipped = ", ".join(f"{k}: {n}" for k, n in sorted(s.skipped.items())) or "-"
        lines.append(
            f"| {s.root} | {s.dest} | {s.files} | {_gb(s.bytes)} | {by_kind} | {s.excluded} | {s.review} "
            f"| {skipped} | {s.dest_exists} | {s.walk_errors} |"
        )
    free = "unknown (target unreachable)" if summary.target_free_bytes is None else f"{_gb(summary.target_free_bytes)} GB"
    lines += [
        "",
        f"Total to copy: {summary.total_files} files, {_gb(summary.total_bytes)} GB",
        f"Free space at target: {free}",
    ]
    if summary.target_free_bytes is not None and summary.total_bytes > summary.target_free_bytes:
        lines.append("WARNING: the plan is larger than the free space at the target.")
    lines += [
        "",
        "Excluded and review items are never copied; they are listed in the CSV so you can copy them by hand.",
        f"To approve: `haversack consolidate approve {plan_id}`",
        "",
    ]
    return "\n".join(lines)


def write_plan_files(session: Session, config: Config, plan_id: int) -> tuple[Path, Path]:
    """Write plan-<id>.csv and plan-<id>-summary.md under data_dir/consolidate/."""
    plan = session.get(ConsolidationPlan, plan_id)
    if plan is None:
        raise ValueError(f"no plan {plan_id}")
    out = config.data_dir / "consolidate"
    out.mkdir(parents=True, exist_ok=True)
    csv_path = out / f"plan-{plan_id}.csv"
    md_path = out / f"plan-{plan_id}-summary.md"
    rows = session.scalars(
        select(ConsolidationItem)
        .where(ConsolidationItem.plan_id == plan_id)
        .order_by(ConsolidationItem.root, ConsolidationItem.rel_path)
    )
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_COLUMNS)
        for i in rows:
            writer.writerow([i.status, i.root, i.rel_path, i.size, i.kind, i.dest_rel])
    md_path.write_text(_render_summary(plan_id, plan, summarize(session, plan_id)), encoding="utf-8")
    return csv_path, md_path
