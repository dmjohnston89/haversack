from pathlib import Path

import typer

from haversack import __version__
from haversack.config import load_config
from haversack.db.engine import init_db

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
