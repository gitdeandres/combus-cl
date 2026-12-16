import typer

from combus import __version__

app = typer.Typer(help="combusCL: ingesta de estaciones y precios de combustible del CNE.")


@app.callback()
def main() -> None:
    """combusCL: ingesta de estaciones y precios de combustible del CNE."""


@app.command()
def version() -> None:
    """Muestra la versión instalada."""
    typer.echo(__version__)
