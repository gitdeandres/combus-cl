from pathlib import Path
from typing import Annotated

import typer

from combus import __version__
from combus.config import DatabaseSettings
from combus.db import connect
from combus.migrate import DEFAULT_DB_DIR
from combus.migrate import migrate as run_migrate

app = typer.Typer(help="combusCL: ingesta de estaciones y precios de combustible del CNE.")


@app.callback()
def main() -> None:
    """combusCL: ingesta de estaciones y precios de combustible del CNE."""


@app.command()
def version() -> None:
    """Muestra la versión instalada."""
    typer.echo(__version__)


@app.command()
def migrate(
    db_dir: Annotated[
        Path, typer.Option(help="Carpeta con schema.sql, seed.sql y migrations/.")
    ] = DEFAULT_DB_DIR,
) -> None:
    """Crea o actualiza la estructura de la base de datos."""
    # pydantic-settings carga los campos desde el entorno; pyright no lo modela.
    settings = DatabaseSettings()  # pyright: ignore[reportCallIssue]
    with connect(settings.database_url.get_secret_value()) as conn:
        result = run_migrate(conn, db_dir)
    if result.initialized:
        typer.echo("Base inicializada con db/schema.sql.")
    elif result.applied:
        typer.echo(f"Migraciones aplicadas: {', '.join(result.applied)}")
    else:
        typer.echo("La base ya está al día.")
