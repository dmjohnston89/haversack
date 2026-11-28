import logging
from pathlib import Path

import typer

from haversack import __version__
from haversack.config import load_config
from haversack.db.engine import init_db, session_factory
from haversack.jobs.worker import run_worker
from haversack.scan.hasher import hash_pending
from haversack.scan.scanner import scan_root, sync_roots
from haversack.sources.readonly import RootUnavailable

app = typer.Typer(help="Haversack: a self-hosted 3D-model library.", no_args_is_help=True)


db_app = typer.Typer(help="Database commands.", no_args_is_help=True)
app.add_typer(db_app, name="db")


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
    port: int = typer.Option(8080, "--port", help="Port to listen on (host is always 127.0.0.1)."),
    reload: bool = typer.Option(False, "--reload", help="Auto-reload on code changes (development)."),
    config: Path | None = typer.Option(None, "--config", help="Path to haversack.toml."),
) -> None:
    """Serve the API and web UI on 127.0.0.1."""
    import os

    import uvicorn

    if config is not None:
        os.environ["HAVERSACK_CONFIG"] = str(config)
    load_config(config)  # fail fast on a bad config
    uvicorn.run("haversack.api.app:app_factory", factory=True, host="127.0.0.1", port=port, reload=reload)
