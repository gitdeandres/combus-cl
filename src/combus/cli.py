from pathlib import Path
from typing import Annotated

import typer

from combus import __version__
from combus.cne.client import CneClient
from combus.config import CneSettings, DatabaseSettings
from combus.db import connect
from combus.ingest import run_ingest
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


@app.command()
def ingest(
    reprocess: Annotated[
        bool, typer.Option(help="Procesa aunque el payload sea idéntico al de la última corrida.")
    ] = False,
    force: Annotated[
        bool, typer.Option(help="Omite las guardas de sanidad (caída de volumen, filas inválidas).")
    ] = False,
) -> None:
    """Descarga las estaciones del CNE y las carga en la base de datos."""
    database = DatabaseSettings()  # pyright: ignore[reportCallIssue]
    cne = CneSettings()  # pyright: ignore[reportCallIssue]
    try:
        with connect(database.database_url.get_secret_value()) as conn, CneClient(cne) as client:
            result = run_ingest(conn, client.fetch_stations, reprocess=reprocess, force=force)
    except Exception as exc:
        typer.echo(f"Ingesta fallida: {type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(1) from exc

    if result.counters is None:
        typer.echo(f"Corrida {result.run_id}: sin cambios en el payload; no se procesó.")
        return
    c = result.counters
    typer.echo(
        f"Corrida {result.run_id}: {c.stations_seen} estaciones, {c.prices_upserted} precios"
        f" nuevos o modificados ({c.prices_changed} filas nuevas en el historial),"
        f" {c.stations_deactivated} desactivadas,"
        f" {c.stations_invalid} estaciones inválidas ({result.errors} errores,"
        f" {result.warnings} advertencias)."
    )
