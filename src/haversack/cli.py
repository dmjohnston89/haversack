import logging
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import typer

from haversack import __version__
from haversack.config import load_config
from haversack.db.backup import backup_db
from haversack.db.engine import init_db, session_factory
from haversack.jobs.worker import run_worker
from haversack.scan.hasher import hash_pending
from haversack.scan.scanner import scan_root, sync_roots
from haversack.sources.readonly import RootUnavailable

app = typer.Typer(help="Haversack: a self-hosted 3D-model library.", no_args_is_help=True)


db_app = typer.Typer(help="Database commands.", no_args_is_help=True)
app.add_typer(db_app, name="db")

reference_app = typer.Typer(help="Compare the index against the November reference scan.", no_args_is_help=True)
app.add_typer(reference_app, name="reference")

consolidate_app = typer.Typer(
    help="Copy model files from PC roots to a new share (plan, approve, copy, verify).", no_args_is_help=True
)
app.add_typer(consolidate_app, name="consolidate")

inbox_app = typer.Typer(help="Import inbox commands.", no_args_is_help=True)
app.add_typer(inbox_app, name="inbox")

support_app = typer.Typer(help="Support detection commands.", no_args_is_help=True)
app.add_typer(support_app, name="support")

seed_app = typer.Typer(help="Seed reference data from the curated folder.", no_args_is_help=True)
app.add_typer(seed_app, name="seed")

geometry_app = typer.Typer(help="Geometry duplicates: same shape, different file.", no_args_is_help=True)
app.add_typer(geometry_app, name="geometry")


@app.callback()
def main() -> None:
    """Haversack command line."""


@app.command()
def version() -> None:
    """Print the Haversack version."""
    typer.echo(__version__)


@db_app.command("init")
def db_init(config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml.")) -> None:
    """Create the database and apply migrations."""
    cfg = load_config(config)
    engine = init_db(cfg)
    engine.dispose()
    typer.echo(str(cfg.db_path))


@db_app.command("backup")
def db_backup(config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml.")) -> None:
    """Back up the database (online copy under data_dir/backups; keeps the newest 7)."""
    cfg = load_config(config)
    try:
        path = backup_db(cfg)
    except (FileNotFoundError, FileExistsError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None
    typer.echo(str(path))


@app.command()
def scan(
    root: str | None = typer.Option(None, "--root", help="Scan only this root."),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Scan enabled roots (read-only) and update the index."""
    cfg = load_config(config)
    engine = init_db(cfg)
    unavailable = False
    try:
        with session_factory(engine)() as session:
            sync_roots(session, cfg)
            names = [r.name for r in cfg.roots if r.enabled and (root is None or r.name == root)]
            if root is not None and not names:
                typer.echo(f"{root}: no such enabled root", err=True)
                raise typer.Exit(2)
            for name in names:
                try:
                    s = scan_root(session, cfg, name)
                except RootUnavailable:
                    typer.echo(f"{name}: ERROR root unavailable", err=True)
                    unavailable = True
                    continue
                typer.echo(
                    f"{name}: seen={s.seen} new={s.new} changed={s.changed} "
                    f"unchanged={s.unchanged} missing={s.missing} errors={s.errors}"
                )
    finally:
        engine.dispose()
    if unavailable:
        raise typer.Exit(1)


@app.command("hash")
def hash_cmd(
    all_: bool = typer.Option(False, "--all", help="Full-hash every file, not just duplicate candidates."),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Fingerprint and hash indexed files (resumable)."""
    cfg = load_config(config)
    engine = init_db(cfg)
    try:
        with session_factory(engine)() as session:
            try:
                s = hash_pending(session, cfg, mode="all" if all_ else "candidates")
            except KeyboardInterrupt:
                session.commit()
                typer.echo("Interrupted: progress saved; run `haversack hash` again to resume.", err=True)
                raise typer.Exit(130)
            typer.echo(
                f"fingerprinted={s.fingerprinted} full_hashed={s.full_hashed} "
                f"files_created={s.files_created} bytes_read={s.bytes_read} errors={s.errors}"
            )
    finally:
        engine.dispose()


@app.command()
def worker(
    once: bool = typer.Option(False, "--once", help="Process queued jobs until none remain, then exit."),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Run the background job worker (low priority)."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    run_worker(load_config(config), once=once)


@app.command()
def serve(
    port: int = typer.Option(8080, "--port", help="Tunnel port (needs [access] in the config)."),
    host: str = typer.Option("127.0.0.1", "--host", help="Address to listen on (a container passes 0.0.0.0)."),
    reload: bool = typer.Option(False, "--reload", help="Auto-reload on code changes (development)."),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Serve the API and web UI: an Access-gated tunnel port and an optional LAN owner port."""
    import asyncio
    import os
    import signal

    import uvicorn

    from haversack.api.app import create_app, plan_servers

    if config is not None:
        os.environ["HAVERSACK_CONFIG"] = str(config)
    cfg = load_config(config)  # fail fast on a bad config
    try:
        plan = plan_servers(cfg, port)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1)
    if reload and len(plan) != 1:
        typer.echo("--reload needs a single port", err=True)
        raise typer.Exit(1)
    for mode, p in plan:
        typer.echo(
            f"tunnel port {p} (Access required)" if mode == "tunnel"
            else f"LAN owner port {p} (no login; never point the tunnel here)"
        )

    if reload:
        os.environ["HAVERSACK_MODE"] = plan[0][0]
        uvicorn.run("haversack.api.app:app_factory", factory=True, host=host, port=plan[0][1], reload=True)
        return

    class _Server(uvicorn.Server):
        def capture_signals(self):  # one handler below stops every server
            import contextlib

            return contextlib.nullcontext()

    servers = [
        _Server(uvicorn.Config(create_app(cfg, mode), host=host, port=p)) for mode, p in plan
    ]

    async def run_all() -> None:
        def stop(signum, frame) -> None:
            for s in servers:
                s.handle_exit(signum, frame)

        previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            await asyncio.gather(*(s.serve() for s in servers))
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)

    asyncio.run(run_all())


def _table(headers: list[str], rows: list[list[object]]) -> str:
    cells = [headers] + [[f"{c:,}" if isinstance(c, int) else str(c) for c in r] for r in rows]
    widths = [max(len(r[i]) for r in cells) for i in range(len(headers))]
    lines = []
    for n, r in enumerate(cells):
        lines.append("  ".join(c.ljust(widths[0]) if i == 0 else c.rjust(widths[i]) for i, c in enumerate(r)))
        if n == 0:
            lines.append("  ".join("-" * w for w in widths))
    return "\n".join(lines)


@inbox_app.command("stats")
def inbox_stats_cmd(
    scope: str | None = typer.Option(None, "--scope", help='Only models of this scope ("<root>" or "<root>/<prefix>").'),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Accept/fix statistics of the review inbox."""
    from haversack.intake.stats import inbox_stats

    cfg = load_config(config)
    engine = init_db(cfg)
    try:
        with session_factory(engine)() as session:
            s = inbox_stats(session, scope)
    finally:
        engine.dispose()

    def rate(value: float | None) -> str:
        return "-" if value is None else f"{value:.1%}"

    typer.echo(_table(
        ["candidates", "accepted_as_is", "accepted_fixed", "merged", "split", "ignored", "pending",
         "files_in_accepted", "accept_rate", "fix_rate"],
        [[s.candidates, s.accepted_as_is, s.accepted_fixed, s.merged, s.split, s.ignored, s.pending,
          s.files_in_accepted, rate(s.accept_rate), rate(s.fix_rate)]],
    ))
    if s.fixed_by_field:
        typer.echo("")
        typer.echo(_table(["fixed_field", "models"], [[k, v] for k, v in s.fixed_by_field.items()]))


def _reviewed_blockers(session) -> str | None:
    """Why the inbox may not be reset (something was reviewed), or None."""
    from sqlalchemy import func, select

    from haversack.db.models import Correction, InboxBatch, Model

    reviewed = session.scalar(select(func.count()).select_from(Model).where(Model.status != "candidate"))
    corrections = session.scalar(select(func.count()).select_from(Correction))
    batches = session.scalar(select(func.count()).select_from(InboxBatch))
    if reviewed or corrections or batches:
        return (
            f"Refusing to reset: the inbox has been reviewed ({reviewed} accepted or ignored model(s), "
            f"{corrections} correction(s), {batches} action batch(es)). Nothing was changed."
        )
    return None


def _refuse(message: str) -> None:
    typer.echo(message, err=True)
    raise typer.Exit(1)


@inbox_app.command("reset")
def inbox_reset_cmd(
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Delete all candidate models and queue a full regroup; refuses once anything was reviewed."""
    import sqlite3

    from sqlalchemy import delete, select

    from haversack.db.models import Job, Model, Suggestion, Variant, VariantFile
    from haversack.jobs.queue import ACTIVE, enqueue

    cfg = load_config(config)
    engine = init_db(cfg)
    try:
        with session_factory(engine)() as session:
            busy = session.scalars(
                select(Job.kind).where(Job.kind.in_(("group", "unpack")), Job.status.in_(ACTIVE)).limit(1)
            ).first()
            if busy:
                _refuse(f"Refusing to reset: a {busy} job is queued or running. Stop the worker or wait for it "
                        "to finish. Nothing was changed.")
            blocker = _reviewed_blockers(session)  # fast fail; re-checked under the write lock below
            if blocker:
                _refuse(blocker)
            try:
                path = backup_db(cfg)
            except (OSError, sqlite3.Error) as exc:
                _refuse(f"Backup failed, nothing was changed: {type(exc).__name__}: {exc}")
            typer.echo(f"Backup: {path}")
            session.rollback()
            conn = session.connection()
            if not conn.connection.dbapi_connection.in_transaction:
                conn.exec_driver_sql("BEGIN IMMEDIATE")  # same as the inbox actions: hold the write lock
            blocker = _reviewed_blockers(session)
            busy = session.scalars(
                select(Job.kind).where(Job.kind.in_(("group", "unpack")), Job.status.in_(ACTIVE)).limit(1)
            ).first()
            if blocker or busy:
                session.rollback()
                _refuse(blocker or f"Refusing to reset: a {busy} job is queued or running. Nothing was changed.")
            candidates = select(Model.id).where(Model.status == "candidate")
            variants = select(Variant.id).where(Variant.model_id.in_(candidates))
            session.execute(delete(Suggestion).where(Suggestion.model_id.in_(candidates)))
            session.execute(delete(VariantFile).where(VariantFile.variant_id.in_(variants)))
            session.execute(delete(Variant).where(Variant.model_id.in_(candidates)))
            removed = session.execute(delete(Model).where(Model.status == "candidate")).rowcount
            session.commit()
            enqueue(session, "group", {})
            typer.echo(f"Deleted {removed} candidate model(s); queued a full group job.")
    finally:
        engine.dispose()


@reference_app.command("import")
def reference_import(
    src: Path = typer.Argument(..., help="Folder containing inventory.csv (and dups.json)."),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Copy the November scan files into the data directory."""
    from haversack.reference.compare import import_reference

    try:
        copied = import_reference(src, load_config(config))
    except FileNotFoundError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2)
    for p in copied:
        typer.echo(str(p))


@reference_app.command("compare")
def reference_compare(
    samples: int = typer.Option(0, "--samples", help="Print up to N example paths per category."),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Compare the index against the imported November scan."""
    from haversack.reference.compare import compare_reference, unconfigured_roots

    cfg = load_config(config)
    engine = init_db(cfg)
    try:
        with session_factory(engine)() as session:
            try:
                roots, dups = compare_reference(session, cfg, max_samples=samples)
                skipped = unconfigured_roots(cfg)
            except FileNotFoundError as exc:
                typer.echo(str(exc), err=True)
                raise typer.Exit(2)
    finally:
        engine.dispose()

    typer.echo(_table(
        ["root", "reference", "filtered", "indexed", "matched", "only_reference", "only_indexed"],
        [[r.root, r.reference_files, r.reference_filtered, r.indexed_files, r.matched, r.only_reference, r.only_indexed]
         for r in roots],
    ))
    if skipped:
        typer.echo(f"not configured: {', '.join(skipped)}")
    typer.echo("")
    typer.echo(_table(
        ["reference_groups", "confirmed", "split", "unhashed", "unmatched", "new_groups", "new_wasted_bytes",
         "new_groups_<50KB", "new_wasted_<50KB"],
        [[dups.reference_groups, dups.confirmed, dups.split, dups.unhashed, dups.unmatched,
          dups.new_groups, dups.new_wasted_bytes, dups.new_groups_small, dups.new_wasted_bytes_small]],
    ))
    if samples > 0:
        sections = [(f"only_reference [{r.root}]", r.only_reference_samples) for r in roots]
        sections += [(f"only_indexed [{r.root}]", r.only_indexed_samples) for r in roots]
        sections += [("split", dups.split_samples), ("new_groups", dups.new_group_samples)]
        for title, items in sections:
            if items:
                typer.echo(f"\n{title}:")
                for item in items[:samples]:
                    typer.echo(f"  {item}")


PROGRESS_SECONDS = 5.0
GB = 1024**3


def _gb(n: int) -> str:
    return f"{n / GB:,.2f}"


@contextmanager
def _consolidate_session(config: Path | None, *, need_section: bool = True):
    cfg = load_config(config)
    if need_section and cfg.consolidate is None:
        typer.echo("No [consolidate] section in the config; see haversack.example.toml for an example.", err=True)
        raise typer.Exit(1)
    engine = init_db(cfg)
    try:
        with session_factory(engine)() as session:
            yield cfg, session
    finally:
        engine.dispose()


def _plan_or_exit(session, plan_id: int):
    from haversack.db.models import ConsolidationPlan

    plan = session.get(ConsolidationPlan, plan_id)
    if plan is None:
        typer.echo(f"No plan {plan_id}.", err=True)
        raise typer.Exit(1)
    return plan


def _print_summary(session, plan_id: int) -> None:
    from haversack.consolidate.planner import summarize

    s = summarize(session, plan_id)
    typer.echo(_table(
        ["source", "dest", "files", "GB", "by kind", "excluded", "review", "dest_exists"],
        [[x.root, x.dest, x.files, _gb(x.bytes),
          ", ".join(f"{k}={v['files']:,}" for k, v in sorted(x.by_kind.items())) or "-",
          x.excluded, x.review, x.dest_exists] for x in s.sources],
    ))
    free = "unknown" if s.target_free_bytes is None else f"{_gb(s.target_free_bytes)} GB"
    typer.echo(f"Total: {s.total_files:,} files, {_gb(s.total_bytes)} GB; target free: {free}")
    if s.target_free_bytes is not None and s.total_bytes > s.target_free_bytes:
        typer.echo("WARNING: the plan is larger than the free space on the target.")
    errors = sum(x.walk_errors for x in s.sources)
    if errors:
        typer.echo(f"WARNING: {errors} folder(s) could not be read while planning.")


def _progress(unit: str):
    """An on_progress callback printing at most every PROGRESS_SECONDS."""
    start = last = time.monotonic()

    def cb(stats, done: int, total: int) -> None:
        nonlocal last
        now = time.monotonic()
        if now - last < PROGRESS_SECONDS:
            return
        last = now
        elapsed = max(now - start, 1e-9)
        if hasattr(stats, "bytes"):
            rate = f", {_gb(stats.bytes)} GB copied, {stats.bytes / GB / elapsed:.3f} GB/s"
        else:
            rate = f", {done / elapsed:.1f} {unit}/s"
        typer.echo(f"{done:,}/{total:,} {unit} done{rate}")

    return cb


@consolidate_app.command("plan")
def consolidate_plan(config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml.")) -> None:
    """Walk the configured sources read-only and write a draft plan."""
    from haversack.consolidate.planner import build_plan, write_plan_files

    with _consolidate_session(config) as (cfg, session):
        try:
            plan_id = build_plan(session, cfg)
        except RootUnavailable as exc:
            typer.echo(f"ERROR root unavailable: {exc}", err=True)
            raise typer.Exit(1)
        typer.echo(f"Plan {plan_id} (draft)")
        _print_summary(session, plan_id)
        for p in write_plan_files(session, cfg, plan_id):
            typer.echo(str(p))


@consolidate_app.command("approve")
def consolidate_approve(
    plan_id: int = typer.Argument(..., help="Plan id."),
    yes: bool = typer.Option(False, "--yes", help="Do not ask for confirmation."),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Approve a draft plan so that it can be copied."""
    with _consolidate_session(config, need_section=False) as (_cfg, session):
        plan = _plan_or_exit(session, plan_id)
        if plan.status == "approved":
            typer.echo(f"Plan {plan_id} is already approved.")
            return
        if plan.status != "draft":
            typer.echo(f"Plan {plan_id} is {plan.status}; only a draft plan can be approved.", err=True)
            raise typer.Exit(1)
        _print_summary(session, plan_id)
        if not yes and not typer.confirm(f"Approve plan {plan_id} for copying?", default=False):
            typer.echo("Not approved.")
            return
        plan.status = "approved"
        plan.approved_at = datetime.now(timezone.utc)
        session.commit()
        typer.echo(f"Plan {plan_id} approved.")


@consolidate_app.command("copy")
def consolidate_copy(
    plan_id: int = typer.Argument(..., help="Plan id."),
    limit: int | None = typer.Option(None, "--limit", min=1, help="Attempt at most this many items."),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Copy the items of an approved plan to the target (never overwrites).

    Exit codes: 0 finished (failed or conflict items only print a warning); 1 unknown plan or no
    [consolidate] section; 2 plan not approved; 3 target problem (missing, aliasing a source, link,
    or config changed since the plan); 4 stopped early (target lost or disk full) or a source root
    was unavailable, so the run is incomplete: run it again; 130 interrupted.
    """
    from haversack.consolidate.copier import copy_plan
    from haversack.consolidate.writer import TargetError

    with _consolidate_session(config) as (cfg, session):
        _plan_or_exit(session, plan_id)
        try:
            s = copy_plan(session, cfg, plan_id, limit=limit, on_progress=_progress("items"))
        except PermissionError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(2)
        except TargetError as exc:
            typer.echo(f"Target problem: {exc}", err=True)
            raise typer.Exit(3)
        except KeyboardInterrupt:
            session.commit()
            typer.echo("Interrupted: run `haversack consolidate copy` again to continue.", err=True)
            raise typer.Exit(130)
        typer.echo(
            f"copied={s.copied} already_present={s.already_present} source_changed={s.source_changed} "
            f"source_missing={s.source_missing} conflict={s.conflict} failed={s.failed} bytes={s.bytes} "
            f"({_gb(s.bytes)} GB)"
        )
        if s.failed or s.conflict:
            typer.echo(
                f"WARNING: {s.failed} failed and {s.conflict} conflict item(s); see `haversack consolidate status`"
                f" (failed items are retried by running copy again; conflicts need a hand fix)."
            )
        incomplete = False
        if s.roots_unavailable:
            typer.echo(f"roots unavailable: {', '.join(s.roots_unavailable)}", err=True)
            incomplete = True
        if s.stopped:
            typer.echo(f"stopped early: {s.stopped}; fix it and run copy again", err=True)
            incomplete = True
        if incomplete:
            raise typer.Exit(4)


@consolidate_app.command("verify")
def consolidate_verify(
    plan_id: int = typer.Argument(..., help="Plan id."),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Hash every copied file at the target and write the report.

    Exit 4 when the target was lost part-way (the rest stays unverified; run verify again).
    """
    from haversack.consolidate.verifier import verify_plan, write_report
    from haversack.consolidate.writer import TargetError

    with _consolidate_session(config) as (cfg, session):
        _plan_or_exit(session, plan_id)
        try:
            s = verify_plan(session, cfg, plan_id, on_progress=_progress("items"))
        except TargetError as exc:
            typer.echo(f"Target problem: {exc}", err=True)
            raise typer.Exit(3)
        except KeyboardInterrupt:
            session.commit()
            typer.echo("Interrupted: run `haversack consolidate verify` again to continue.", err=True)
            raise typer.Exit(130)
        typer.echo(
            f"verified={s.verified} verify_failed={s.verify_failed} "
            f"source_changed_after_copy={s.source_changed_after_copy}"
        )
        for p in write_report(session, cfg, plan_id):
            typer.echo(str(p))
        if s.stopped_target_lost:
            typer.echo("stopped early: the target was lost; run verify again", err=True)
            raise typer.Exit(4)


@consolidate_app.command("status")
def consolidate_status(
    plan_id: int | None = typer.Argument(None, help="Plan id (default: the latest that is not still building)."),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Show a plan's status and item counts."""
    from sqlalchemy import func, select

    from haversack.db.models import ConsolidationItem, ConsolidationPlan

    with _consolidate_session(config, need_section=False) as (_cfg, session):
        if plan_id is None:
            plan_id = session.scalar(
                select(func.max(ConsolidationPlan.id)).where(ConsolidationPlan.status != "building")
            ) or session.scalar(select(func.max(ConsolidationPlan.id)))
            if plan_id is None:
                typer.echo("No consolidation plans yet.")
                return
        plan = _plan_or_exit(session, plan_id)
        when = f"created {plan.created_at:%Y-%m-%d %H:%M}"
        if plan.approved_at:
            when += f", approved {plan.approved_at:%Y-%m-%d %H:%M}"
        typer.echo(f"Plan {plan.id}: {plan.status} ({when})")
        rows = session.execute(
            select(ConsolidationItem.status, func.count(), func.coalesce(func.sum(ConsolidationItem.size), 0))
            .where(ConsolidationItem.plan_id == plan_id)
            .group_by(ConsolidationItem.status)
            .order_by(ConsolidationItem.status)
        ).all()
        typer.echo(_table(["status", "items", "GB"], [[st, n, _gb(sz)] for st, n, sz in rows]))


@inbox_app.command("fill-thumbnails")
def inbox_fill_thumbnails_cmd(
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Give accepted models without a thumbnail the preview inside one of their 3MF or Lychee files.

    Only empty thumbnails are filled, only from a project file that has a preview (a 3MF first);
    sources are only read.
    "Undo last" in the inbox reverses it.
    """
    import sqlite3

    from sqlalchemy import select

    from haversack.db.models import File, Location, Model, Variant, VariantFile
    from haversack.intake import actions
    from haversack.intake.previews import PREVIEW_EXTS, project_preview
    from haversack.sources.locate import file_paths
    from haversack.sources.readonly import open_ro

    cfg = load_config(config)
    engine = init_db(cfg)
    try:
        with session_factory(engine)() as session:
            rows = session.execute(
                select(Model.id, VariantFile.file_id, VariantFile.format)
                .join(Variant, Variant.model_id == Model.id)
                .join(VariantFile, VariantFile.variant_id == Variant.id)
                .join(Location, Location.id == VariantFile.location_id)
                .where(Model.status == "accepted", Model.thumbnail_file_id.is_(None), VariantFile.format.in_(PREVIEW_EXTS))
                .order_by(Model.id, Location.id)
            ).all()
            rows.sort(key=lambda r: (r[0], PREVIEW_EXTS.index(r[2])))  # stable: a 3MF before a scene
            picks: dict[int, int] = {}
            for model_id, file_id, fmt in rows:  # reads sources before taking the write lock
                if model_id in picks:
                    continue
                f = session.get(File, file_id)
                for path in file_paths(session, cfg, f) if f is not None else ():
                    try:
                        with open_ro(path) as fh:
                            if project_preview(fh, fmt) is not None:
                                picks[model_id] = file_id
                    except OSError:
                        continue
                    break
            session.rollback()
            if picks:
                try:
                    typer.echo(f"Backup: {backup_db(cfg)}")
                except (OSError, sqlite3.Error) as exc:
                    _refuse(f"Backup failed, nothing was changed: {type(exc).__name__}: {exc}")
            _, n = actions.fill_thumbnails(session, picks)
            session.commit()
            typer.echo(f"Filled {n} thumbnail(s).")
    finally:
        engine.dispose()


@inbox_app.command("resuggest")
def inbox_resuggest_cmd(
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Re-run the suggestion rules on every candidate (after the rules changed).

    Fields you set yourself are never touched; only unpinned pending suggestions are replaced.
    """
    import sqlite3

    from sqlalchemy import select

    from haversack.db.models import Model
    from haversack.intake.rules import active_rules
    from haversack.intake.suggest import suggest_for

    cfg = load_config(config)
    engine = init_db(cfg)
    try:
        with session_factory(engine)() as session:
            try:
                path = backup_db(cfg)
            except (OSError, sqlite3.Error) as exc:
                _refuse(f"Backup failed, nothing was changed: {type(exc).__name__}: {exc}")
            typer.echo(f"Backup: {path}")
            session.rollback()
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            rules = active_rules(session)
            models = session.scalars(select(Model).where(Model.status == "candidate").order_by(Model.id)).all()
            for model in models:
                suggest_for(session, model, rules, cfg)
            session.commit()
            typer.echo(f"Re-suggested {len(models)} candidate(s).")
    finally:
        engine.dispose()


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value:.1%}"


@support_app.command("measure")
def support_measure_cmd(
    sample: int = typer.Option(2000, "--sample", help="Geometry sample size (half presupported, half unsupported)."),
    seed: int = typer.Option(1, "--seed", help="Seed for the sample and the train/test split."),
    max_mb: int = typer.Option(300, "--max-mb", help="Skip STL files larger than this many MB."),
    no_geometry: bool = typer.Option(False, "--no-geometry", help="Measure twin matching only."),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Measure twin matching and the geometry detector against files whose names state support.

    Reads only; writes report.json and samples.csv under data_dir/support-measure/.
    """
    from haversack.support.measure import (
        MIN_SHIP_CALLS, SHIP_PRECISION, ground_truth, measure_geometry, measure_twins, prevalence_pre, sample_geometry,
    )
    from haversack.support.report import write_reports

    cfg = load_config(config)
    engine = init_db(cfg)
    geo = None
    try:
        with session_factory(engine)() as session:
            items = ground_truth(session, cfg)
            twin = measure_twins(items)
            if not no_geometry:
                max_bytes = max_mb * 1024**2
                samples = sample_geometry(items, sample, seed, max_bytes)

                def progress(n: int, total: int) -> None:
                    if n % 100 == 0 or n == total:
                        typer.echo(f"  geometry: {n:,}/{total:,} meshes read", err=True)

                geo = measure_geometry(session, cfg, samples, seed, prevalence_pre(items),
                                       max_bytes=max_bytes, progress=progress)
            session.rollback()
    finally:
        engine.dispose()

    typer.echo("Twin matching (each labelled file's label hidden and predicted from its twins)")
    typer.echo(_table(
        ["rule", "predicted", "correct", "precision"],
        [[op, r["predicted"], r["correct"], _pct(r["precision"])] for op, r in twin.per_rule.items()],
    ))
    typer.echo(f"labelled: {twin.labelled:,}  unlabelled: {twin.unlabelled:,}  coverage: {_pct(twin.coverage)}  "
               f"would label: {twin.would_label:,} unlabelled file(s)")
    op = twin.opposite_pairs
    typer.echo(f"opposite pairs (a true supported/unsupported pair): predicted {op['predicted']:,}  "
               f"correct {op['correct']:,}  precision {_pct(op['precision'])}")
    typer.echo(f"same-label copies: {twin.same_label_copies:,} (same-label copies are files the live rule never touches "
               "while both are labelled, but which it would mislabel if one copy lost its marker)")
    typer.echo("")
    if geo is None:
        typer.echo("Geometry: skipped (--no-geometry)")
    else:
        t = geo.thresholds
        typer.echo(f"Geometry (thresholds tuned on {geo.train_size:,} train meshes, scored on {geo.test_size:,} test meshes)")
        per_class = ", ".join(f"{k} {v:,}" for k, v in geo.per_class.items())
        typer.echo(f"sampled: {geo.sampled:,} of {geo.requested:,} requested ({per_class})")
        if geo.short:
            typer.echo("short: " + ", ".join(f"{k} {v:,} fewer than half" for k, v in geo.short.items()))
        typer.echo("skipped: " + ", ".join(f"{k} {v:,}" for k, v in geo.skipped.items()))
        typer.echo(f"thresholds: min_raft_area={t.min_raft_area} min_struts={t.min_struts} "
                   f"max_strut_fill={t.max_strut_fill} min_low_share={t.min_low_share}")
        s = geo.test
        typer.echo(_table(
            ["metric", "test"],
            [["precision_pre", _pct(s["precision_pre"])],
             [f"precision_pre lower 95% ({s['calls_pre']:,} calls)", _pct(s["precision_pre_lower95"])],
             [f"precision_pre_weighted ({geo.prevalence_pre:.0%} pre)", _pct(s["precision_pre_weighted"])],
             ["recall_pre", _pct(s["recall_pre"])],
             ["precision_unsup", _pct(s["precision_unsup"])],
             ["coverage", _pct(s["coverage"])]],
        ))
        preds = ("presupported", "unsupported", "unsure")
        typer.echo(_table(
            ["truth / predicted", *preds],
            [[truth, *(s["confusion"][(truth, p)] for p in preds)] for truth in ("presupported", "unsupported")],
        ))
        typer.echo(f"time per mesh: median {geo.seconds_median:.2f} s, p95 {geo.seconds_p95:.2f} s; "
                   f"peak RSS {geo.peak_rss_mb:,.0f} MB")
        verdict = "yes" if geo.ships else "no"
        typer.echo(f"Geometry ships: {verdict} (bar: presupported precision >= {SHIP_PRECISION:.0%} raw and reweighted, over at least {MIN_SHIP_CALLS} calls)")
    folder = write_reports(cfg, twin, geo, geo.rows if geo is not None else [])
    typer.echo(f"Report: {folder}")


@geometry_app.command("scan")
def geometry_scan_cmd(
    limit: int | None = typer.Option(None, "--limit", help="Stop after this many files of each sort."),
    max_mb: int = typer.Option(300, "--max-mb", help="Skip files larger than this many MB."),
    no_scenes: bool = typer.Option(False, "--no-scenes", help="Skip the meshes inside Lychee scenes (.lys)."),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Compute geometry signatures for hashed STL and OBJ files, and for the meshes inside Lychee
    scenes (reads sources only; resumable)."""
    from haversack.meshdup.scenes import scan_scenes
    from haversack.meshdup.store import scan_signatures

    cfg = load_config(config)
    engine = init_db(cfg)
    passes = [("mesh files", "files", scan_signatures)]
    if not no_scenes:
        passes.append(("Lychee scenes", "scenes", scan_scenes))
    try:
        with session_factory(engine)() as session:
            for label, noun, scan in passes:

                def progress(st, noun=noun) -> None:
                    typer.echo(f"  {st.done:,} {noun} read ({st.ok:,} signed)", err=True)

                try:
                    st = scan(session, cfg, limit=limit, max_bytes=max_mb * 1024**2, progress=progress)
                except KeyboardInterrupt:
                    session.rollback()
                    typer.echo("Interrupted: progress saved; run `haversack geometry scan` again to resume.", err=True)
                    raise typer.Exit(130)
                skipped = ", ".join(f"{k} {v:,}" for k, v in sorted(st.skipped.items())) or "none"
                typer.echo(f"{label}: signed={st.ok:,} skipped: {skipped}; remaining={st.remaining:,}")
    finally:
        engine.dispose()


@geometry_app.command("report")
def geometry_report_cmd(
    top: int = typer.Option(20, "--top", help="Groups to print."),
    no_likely: bool = typer.Option(False, "--no-likely", help="Skip the likely-duplicate comparison."),
    write_csv: bool = typer.Option(False, "--csv", help="Also write every group to a CSV under data_dir/geometry-report/."),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Report different files that hold the same shape. Reads the database only; removes nothing."""
    from haversack.meshdup.report import write_groups_csv
    from haversack.meshdup.store import geometry_report

    cfg = load_config(config)
    engine = init_db(cfg)
    try:
        with session_factory(engine)() as session:
            rep = geometry_report(session, likely=not no_likely)
            session.rollback()
    finally:
        engine.dispose()

    statuses = ", ".join(f"{k} {v:,}" for k, v in sorted(rep.by_status.items())) or "none"
    typer.echo(f"signatures: {rep.signatures:,} ({statuses}); not yet scanned: {rep.pending:,}")
    labels = {
        "same_geometry": "Same triangles, different file",
        "moved": "Same triangles, moved",
        "likely": "Likely the same shape (check before trusting)",
    }
    for tier, label in labels.items():
        tier_groups = [g for g in rep.groups if g.tier == tier]
        n_files = sum(len(g.files) for g in tier_groups)
        spare = sum(g.spare_bytes for g in tier_groups)
        typer.echo(f"{label}: {len(tier_groups):,} group(s), {n_files:,} file(s), {_gb(spare)} GB beyond one copy each")
    if rep.truncated:
        typer.echo(f"The likely comparison stopped after {rep.comparisons:,} pairs; more may exist.")
    for g in rep.groups[:top]:
        typer.echo("")
        typer.echo(f"[{labels[g.tier]}]")
        typer.echo(_table(
            ["file", "MB", "triangles", "copies", "path"],
            [[f.file_id, f"{f.size / 1024**2:.1f}", f"{f.triangles:,}", f.copies, f.path] for f in g.files],
        ))
    if write_csv:
        typer.echo(f"CSV: {write_groups_csv(cfg, rep)}")


@geometry_app.command("scenes")
def geometry_scenes_cmd(
    top: int = typer.Option(20, "--top", help="Scenes to print."),
    no_likely: bool = typer.Option(False, "--no-likely", help="Match on equal triangles only."),
    write_csv: bool = typer.Option(False, "--csv", help="Also write every scene mesh to a CSV under data_dir/geometry-report/."),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Report which mesh files each scanned Lychee scene was built from. Reads the database only."""
    from haversack.meshdup.report import write_scenes_csv
    from haversack.meshdup.scenes import scene_report

    cfg = load_config(config)
    engine = init_db(cfg)
    try:
        with session_factory(engine)() as session:
            rep = scene_report(session, likely=not no_likely)
            session.rollback()
    finally:
        engine.dispose()

    statuses = ", ".join(f"{k} {v:,}" for k, v in sorted(rep.by_status.items())) or "none"
    typer.echo(f"scenes: {sum(rep.by_status.values()):,} ({statuses}); not yet scanned: {rep.pending:,}")
    with_match = sum(1 for s in rep.scenes if s.matched)
    typer.echo(f"meshes inside scenes: {rep.meshes:,}; matched to a mesh file: {rep.matched:,} "
               f"({with_match:,} of {len(rep.scenes):,} scenes have a match)")
    tiers = {"same_geometry": "same", "moved": "moved", "likely": "likely"}
    for s in rep.scenes[:top]:
        typer.echo("")
        note = f", {s.skipped} unreadable" if s.skipped else ""
        typer.echo(f"[scene {s.file_id}] {s.path} ({s.matched}/{len(s.meshes)} matched{note})")
        rows = []
        for m in s.meshes:
            if not m.matches:
                rows.append([m.name, f"{m.triangles:,}", "-", "", ""])
            for match in m.matches:
                rows.append([m.name, f"{m.triangles:,}", tiers[match.tier], match.file.file_id, match.file.path])
        if rows:
            typer.echo(_table(["mesh", "triangles", "match", "file", "path"], rows))
    if write_csv:
        typer.echo(f"CSV: {write_scenes_csv(cfg, rep)}")


@seed_app.command("scan")
def seed_scan_cmd(config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml.")) -> None:
    """Back up the database, then propose categories and creators (keeping the owner's review)."""
    import sqlite3

    from haversack.seed import store

    cfg = load_config(config)
    if cfg.curated is None:
        _refuse("No [curated] section in the config; nothing to scan.")
    engine = init_db(cfg)
    try:
        try:
            typer.echo(f"Backup: {backup_db(cfg)}")
        except (OSError, sqlite3.Error) as exc:
            _refuse(f"Backup failed, nothing was changed: {type(exc).__name__}: {exc}")
        with session_factory(engine)() as session:
            counts = store.scan(session, cfg)
            session.commit()
    finally:
        engine.dispose()
    typer.echo(_table(["proposals", "new", "kept"],
                      [[kind, counts[kind]["new"], counts[kind]["kept"]] for kind in ("categories", "creators")]))
    folders = counts["folders"]
    typer.echo(f"Folders: {folders['mapped']:,} mapped, {folders['unsorted']:,} unsorted")
    if (counts.get("keywords_file") or "").startswith("skipped: "):
        typer.echo(f"Keywords file skipped: {counts['keywords_file'].removeprefix('skipped: ')}")


@seed_app.command("report")
def seed_report_cmd(config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml.")) -> None:
    """The confirmed category tree, creators and aliases, and curated files with NAS copies."""
    from haversack.seed import store

    cfg = load_config(config)
    engine = init_db(cfg)
    try:
        with session_factory(engine)() as session:
            rep = store.report(session, cfg)
    finally:
        engine.dispose()
    cats, creators, files = rep["categories"], rep["creators"], rep["curated_files"]
    typer.echo(f"Categories: {cats['confirmed']:,} confirmed, {cats['proposed']:,} proposed")
    typer.echo(f"Folders: {rep['folders']['mapped']:,} mapped, {rep['folders']['unsorted']:,} unsorted")
    if cats["tree"]:
        typer.echo(_table(["category", "files", "keywords", "applied"],
                          [[t["path"], t["files"], t["keywords"], "yes" if t["id"] is not None else "no"]
                           for t in cats["tree"]]))
    if cats["by_set"]:
        typer.echo("")
        typer.echo(_table(["set", "confirmed", "proposed"],
                          [[k, v["confirmed"], v["proposed"]] for k, v in cats["by_set"].items()]))
    typer.echo("")
    typer.echo(f"Creators: {creators['confirmed']:,} confirmed, {creators['aliases']:,} aliases")
    if creators["items"]:
        typer.echo(_table(["creator", "aliases", "applied", "source"],
                          [[c["name"], c["aliases"], "yes" if c["applied"] else "no", c["source"] or "-"]
                           for c in creators["items"]]))
    typer.echo("")
    typer.echo(f"Curated mesh files: {files['total']:,}, with_nas_copy {files['with_nas_copy']:,}, "
               f"nas_copy_under_creator {files['nas_copy_under_creator']:,}")
    typer.echo(_table(["set", "files", "with_nas_copy"],
                      [["(all)", files["total"], files["with_nas_copy"]],
                       *([k or "(top)", v["total"], v["with_nas_copy"]] for k, v in files["by_set"].items())]))
