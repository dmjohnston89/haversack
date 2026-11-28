"""Read every copy back, compare it to the source hash, and write the safe-to-remove report.

Haversack never deletes anything. This module only reads sources and the target, and writes the
report files under data_dir/consolidate/.
"""

import csv
import os
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from haversack.config import Config
from haversack.consolidate.writer import check_target
from haversack.db.models import ConsolidationItem, ConsolidationPlan
from haversack.scan.hashing import full_hash
from haversack.sources.readonly import fs_path

COMMIT_ITEMS = 50
TOP_LEVEL = "(top level)"
HEADLINE = "Haversack never deletes. Remove PC copies yourself, using only folders marked safe."


@dataclass
class VerifyStats:
    verified: int = 0
    verify_failed: int = 0
    source_changed_after_copy: int = 0


def _source_state(roots: dict[str, Path], root: str, rel_path: str, size: int, mtime_ns: int) -> str | None:
    """None when the source still matches what was planned; else 'changed' or 'missing'."""
    root_path = roots.get(root)
    if root_path is None:
        return "missing"
    try:
        st = os.stat(fs_path(root_path / rel_path))
    except OSError:
        return "missing"
    if st.st_size != size or st.st_mtime_ns != mtime_ns:
        return "changed"
    return None


def verify_plan(
    session: Session,
    config: Config,
    plan_id: int,
    *,
    on_progress: Callable[[VerifyStats, int, int], None] | None = None,
) -> VerifyStats:
    """Hash the destination of every `copied` item; resumable, since only `copied` items are touched."""
    if session.get(ConsolidationPlan, plan_id) is None:
        raise ValueError(f"no plan {plan_id}")
    target = check_target(config)
    roots = {r.name: r.path for r in config.roots}
    rows = session.execute(
        select(
            ConsolidationItem.id, ConsolidationItem.root, ConsolidationItem.rel_path, ConsolidationItem.size,
            ConsolidationItem.mtime_ns, ConsolidationItem.dest_rel, ConsolidationItem.src_hash,
        )
        .where(ConsolidationItem.plan_id == plan_id, ConsolidationItem.status == "copied")
        .order_by(ConsolidationItem.id)
    ).all()
    session.commit()  # no database lock is held while hashing

    stats = VerifyStats()
    pending: list[tuple[int, dict]] = []

    def flush() -> None:
        for item_id, values in pending:
            session.execute(update(ConsolidationItem).where(ConsolidationItem.id == item_id).values(**values))
        session.commit()
        pending.clear()

    try:
        for n, (item_id, root, rel_path, size, mtime_ns, dest_rel, src_hash) in enumerate(rows, 1):
            try:
                dst_hash = full_hash(Path(fs_path(target / dest_rel)))
            except OSError as exc:
                values = {"status": "verify_failed", "dst_hash": None, "error": f"unreadable: {exc}"}
                stats.verify_failed += 1
            else:
                if src_hash is not None and dst_hash == src_hash:
                    values = {
                        "status": "verified", "dst_hash": dst_hash, "error": None,
                        "verified_at": datetime.now(timezone.utc),
                    }
                    stats.verified += 1
                    if _source_state(roots, root, rel_path, size, mtime_ns) is not None:
                        stats.source_changed_after_copy += 1
                else:
                    values = {"status": "verify_failed", "dst_hash": dst_hash, "error": "hash mismatch"}
                    stats.verify_failed += 1
            pending.append((item_id, values))
            if on_progress:
                on_progress(stats, n, len(rows))
            if len(pending) >= COMMIT_ITEMS:
                flush()
    finally:
        flush()
    return stats


def _group_of(rel_path: str) -> tuple[bool, str]:
    parts = rel_path.replace("\\", "/").split("/")
    return (True, TOP_LEVEL) if len(parts) == 1 else (False, parts[0])


def write_report(session: Session, config: Config, plan_id: int) -> tuple[Path, Path]:
    """Write verify-<id>.md and manifest-<id>.csv under data_dir/consolidate/."""
    if session.get(ConsolidationPlan, plan_id) is None:
        raise ValueError(f"no plan {plan_id}")
    roots = {r.name: r.path for r in config.roots}
    items = list(
        session.scalars(
            select(ConsolidationItem).where(ConsolidationItem.plan_id == plan_id).order_by(ConsolidationItem.id)
        )
    )
    out = config.data_dir / "consolidate"
    out.mkdir(parents=True, exist_ok=True)
    md_path = out / f"verify-{plan_id}.md"
    csv_path = out / f"manifest-{plan_id}.csv"

    # (root, is_top, folder) -> status counts / count of files flagged after copy
    counts: dict[tuple, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    flagged: dict[tuple, int] = defaultdict(int)
    flagged_items: list[tuple[ConsolidationItem, str]] = []
    verified_rows = 0
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["root", "rel_path", "size", "blake2b", "dest_rel", "status"])
        for it in items:
            is_top, folder = _group_of(it.rel_path)
            key = (it.root, is_top, folder)
            counts[key][it.status] += 1
            if it.status == "verified":
                w.writerow([it.root, it.rel_path, it.size, it.dst_hash, it.dest_rel, it.status])
                verified_rows += 1
                state = _source_state(roots, it.root, it.rel_path, it.size, it.mtime_ns)
                if state is not None:
                    flagged[key] += 1
                    flagged_items.append((it, state))

    def is_safe(key: tuple) -> bool:
        c = counts[key]
        return sum(c.values()) == c.get("verified", 0) and flagged[key] == 0

    total: dict[str, int] = defaultdict(int)
    for c in counts.values():
        for s, n in c.items():
            total[s] += n
    lines = [f"# Verification report, plan {plan_id}", "", f"**{HEADLINE}**", ""]
    lines.append(
        "Items: " + ", ".join(f"{n} {s}" for s, n in sorted(total.items())) + f". Manifest rows: {verified_rows}."
    )
    lines.append("")
    for root in sorted({k[0] for k in counts}):
        lines += [f"## {root}", ""]
        keys = sorted((k for k in counts if k[0] == root), key=lambda k: (not k[1], k[2].lower()))
        for key in keys:
            c = counts[key]
            name = key[2]
            detail = ", ".join(f"{n} {s}" for s, n in sorted(c.items()))
            if is_safe(key):
                lines.append(f"- **{name}: safe to remove from PC** ({detail})")
                continue
            reasons = []
            if c.get("excluded", 0) or c.get("review", 0):
                reasons.append(
                    f"{c.get('excluded', 0)} excluded and {c.get('review', 0)} review file(s) were NOT copied; "
                    "removing this folder would lose them"
                )
            other = {s: n for s, n in c.items() if s not in ("verified", "excluded", "review")}
            if other:
                reasons.append("not verified: " + ", ".join(f"{n} {s}" for s, n in sorted(other.items())))
            if flagged[key]:
                reasons.append(
                    f"{flagged[key]} file(s) changed or missing at the source after copy, review before deleting"
                )
            lines.append(f"- {name}: NOT safe ({detail}). " + "; ".join(reasons))
        lines.append("")

    lines += ["## Source changed after copy, review before deleting", ""]
    if flagged_items:
        lines += [f"- {it.root}/{it.rel_path} (source {state})" for it, state in flagged_items]
    else:
        lines.append("None.")
    lines += ["", "## Items not verified", ""]
    rest = [it for it in items if it.status != "verified"]
    if rest:
        for it in rest:
            extra = f": {it.error}" if it.error else ""
            lines.append(f"- [{it.status}] {it.root}/{it.rel_path}{extra}")
    else:
        lines.append("None.")
    lines.append("")
    md_path.write_text("\n".join(lines), encoding="utf-8")
    return md_path, csv_path
