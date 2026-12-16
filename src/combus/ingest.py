"""Orquestación de una corrida de ingesta (diseño §4)."""

import contextlib
from collections.abc import Callable
from dataclasses import dataclass

import psycopg

from combus.cne.client import StationsDownload
from combus.cne.models import parse_stations
from combus.guards import GuardError, check
from combus.load import load
from combus.normalize import Issue, normalize
from combus.runs import (
    RunCounters,
    finish_run,
    last_succeeded_hash,
    last_succeeded_stations,
    record_issues,
    start_run,
)


@dataclass(frozen=True)
class IngestResult:
    run_id: int
    status: str
    counters: RunCounters | None
    errors: int
    warnings: int


def run_ingest(
    conn: psycopg.Connection,
    fetch: Callable[[], StationsDownload],
    *,
    reprocess: bool = False,
    force: bool = False,
) -> IngestResult:
    """Ejecuta una corrida. ``conn`` debe estar en autocommit (ver ``combus.db.connect``).

    Si algo falla, no se modifica ningún dato: la corrida queda ``failed`` y se relanza el error.
    Con ``reprocess`` se procesa aunque el payload sea idéntico al de la última corrida exitosa.
    Con ``force`` se omiten las guardas de sanidad (``GuardError``), p. ej. ante un cierre masivo
    legítimo de estaciones.
    """
    run_id = start_run(conn)
    try:
        download = fetch()
        if not reprocess and download.sha256 == last_succeeded_hash(conn):
            finish_run(conn, run_id, "skipped_unchanged", sha256=download.sha256)
            return IngestResult(run_id, "skipped_unchanged", None, 0, 0)

        parsed = parse_stations(download.data)
        fuels = dict(conn.execute("SELECT code, unit FROM combus.fuel_type").fetchall())
        data = normalize(parsed.stations, fuels)

        issues = [Issue(_strip(e.station_code), f"contrato: {e.detail}") for e in parsed.errors]
        issues += data.issues
        # Estaciones cuya fila vino inválida: no se desactivan aunque falten en la carga.
        contract_codes = {_strip(e.station_code) for e in parsed.errors}
        keep_active = data.rejected_codes | {c for c in contract_codes if c is not None}
        invalid_stations = len(parsed.errors) + data.rejected_rows

        if not force:
            try:
                check(
                    total_rows=len(parsed.stations) + len(parsed.errors),
                    valid_stations=len(data.stations),
                    invalid_rows=invalid_stations,
                    previous_stations=last_succeeded_stations(conn),
                )
            except GuardError:
                # No se escribe ningún dato, pero las incidencias sirven para diagnosticar.
                with contextlib.suppress(psycopg.Error):
                    record_issues(conn, run_id, issues)
                raise

        with conn.transaction():
            loaded = load(conn, data, keep_active=keep_active)
            record_issues(conn, run_id, issues)
            counters = RunCounters(
                stations_seen=loaded.stations_seen,
                stations_invalid=invalid_stations,
                stations_deactivated=loaded.stations_deactivated,
                prices_upserted=loaded.prices_upserted,
                prices_changed=loaded.history_rows,
            )
            finish_run(conn, run_id, "succeeded", sha256=download.sha256, counters=counters)
    except Exception as exc:
        with contextlib.suppress(psycopg.Error):
            finish_run(conn, run_id, "failed", error_message=f"{type(exc).__name__}: {exc}")
        raise

    errors = sum(1 for i in issues if i.severity == "error")
    return IngestResult(run_id, "succeeded", counters, errors, len(issues) - errors)


def _strip(code: str | None) -> str | None:
    return (code.strip() or None) if code is not None else None
