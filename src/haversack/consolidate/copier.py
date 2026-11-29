"""Copy an approved consolidation plan to the target, item by item and resumably.

This module only reads sources and records results; every write to the target goes through `writer`.
"""

import errno
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from haversack.config import Config
from haversack.consolidate.writer import (
    ConflictError,
    SourceChangedError,
    check_plan_paths,
    check_target,
    copy_file,
    remove_stale_partial,
)
from haversack.db.models import ConsolidationItem, ConsolidationPlan
from haversack.sources.readonly import fs_path

COMMIT_ITEMS = 50
COMMIT_BYTES = 1024**3


@dataclass
class CopyStats:
    copied: int = 0
    already_present: int = 0
    source_changed: int = 0
    source_missing: int = 0
    conflict: int = 0
    failed: int = 0
    bytes: int = 0
    roots_unavailable: list[str] = field(default_factory=list)  # items of these stay retryable (failed)
    stopped: str | None = None  # 'target lost' or 'disk full' when the run ended early


def copy_plan(
    session: Session,
    config: Config,
    plan_id: int,
    *,
    limit: int | None = None,
    on_progress: Callable[[CopyStats, int, int], None] | None = None,
) -> CopyStats:
    """Copy `planned` (and retry `failed`) items of an approved plan, in id order.

    `limit` counts items attempted. `on_progress(stats, attempted, total)` is called after each item.
    Results are committed every COMMIT_ITEMS items or COMMIT_BYTES copied, never during source I/O.
    """
    plan = session.get(ConsolidationPlan, plan_id)
    if plan is None:
        raise ValueError(f"no plan {plan_id}")
    if plan.status != "approved":
        raise PermissionError(f"plan {plan_id} is {plan.status!r}; only an approved plan can be copied")
    target = check_target(config)
    check_plan_paths(plan, config)
    roots = {r.name: r.path for r in config.roots}
    rows = session.execute(
        select(
            ConsolidationItem.id, ConsolidationItem.root, ConsolidationItem.rel_path,
            ConsolidationItem.size, ConsolidationItem.mtime_ns, ConsolidationItem.dest_rel,
        )
        .where(ConsolidationItem.plan_id == plan_id, ConsolidationItem.status.in_(("planned", "failed")))
        # Path order, not insertion order: item ids follow the planner's directory walk, whose order
        # depends on the filesystem (NTFS sorts names, ext4 does not). Copies and --limit stay predictable.
        .order_by(ConsolidationItem.root, ConsolidationItem.rel_path)
    ).all()
    if limit is not None:
        rows = rows[:limit]
    session.commit()  # end the read transaction: no database lock is held while copying

    stats = CopyStats()
    pending: list[tuple[int, dict]] = []
    pending_bytes = 0

    def flush() -> None:
        nonlocal pending_bytes
        for item_id, values in pending:
            session.execute(update(ConsolidationItem).where(ConsolidationItem.id == item_id).values(**values))
        session.commit()
        pending.clear()
        pending_bytes = 0

    try:
        for n, (item_id, root, rel_path, size, mtime_ns, dest_rel) in enumerate(rows, 1):
            values: dict = {"error": None}
            stop = False
            root_path = roots.get(root)
            if root_path is None:
                values.update(status="failed", error=f"root {root!r} is not configured")
                stats.failed += 1
            else:
                src = root_path / rel_path
                try:
                    st = os.stat(fs_path(src))
                except FileNotFoundError:
                    if os.path.isdir(fs_path(root_path)):
                        values["status"] = "source_missing"
                        stats.source_missing += 1
                    else:  # the whole root is gone (unmounted?): not the file's fault, retry later
                        values.update(status="failed", error=f"root {root!r} is unavailable")
                        stats.failed += 1
                        if root not in stats.roots_unavailable:
                            stats.roots_unavailable.append(root)
                except OSError as exc:
                    values.update(status="failed", error=str(exc))
                    stats.failed += 1
                else:
                    if st.st_size != size or st.st_mtime_ns != mtime_ns:
                        values["status"] = "source_changed"
                        stats.source_changed += 1
                    else:
                        try:
                            remove_stale_partial(target, dest_rel)
                            digest, created = copy_file(src, target, dest_rel, expect=(size, mtime_ns))
                        except SourceChangedError as exc:
                            values.update(status="source_changed", error=str(exc))
                            stats.source_changed += 1
                        except ConflictError as exc:
                            values.update(status="conflict", error=str(exc))
                            stats.conflict += 1
                        except (OSError, ValueError) as exc:
                            values.update(status="failed", error=str(exc))
                            stats.failed += 1
                            if isinstance(exc, OSError):
                                if exc.errno == errno.ENOSPC:
                                    stats.stopped = "disk full"
                                elif not os.path.isdir(fs_path(target)):
                                    stats.stopped = "target lost"
                            stop = stats.stopped is not None
                        else:
                            values.update(status="copied", src_hash=digest, copied_at=datetime.now(timezone.utc))
                            if created:
                                stats.copied += 1
                                stats.bytes += size
                                pending_bytes += size
                            else:
                                stats.already_present += 1
            pending.append((item_id, values))
            if on_progress:
                on_progress(stats, n, len(rows))
            if stop or len(pending) >= COMMIT_ITEMS or pending_bytes >= COMMIT_BYTES:
                flush()
            if stop:
                break
    finally:
        flush()
    return stats
