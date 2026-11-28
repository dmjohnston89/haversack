from pathlib import Path

import typer

from haversack import __version__
from haversack.config import load_config
from haversack.db.engine import init_db, session_factory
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
