import typer

from haversack import __version__

app = typer.Typer(help="Haversack: a self-hosted 3D-model library.", no_args_is_help=True)


@app.callback()
def main() -> None:
    """Haversack command line."""


@app.command()
def version() -> None:
    """Print the Haversack version."""
    typer.echo(__version__)
