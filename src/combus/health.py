"""Chequeo de salud del pipeline (diseño §9)."""

from dataclasses import dataclass
from datetime import timedelta

import psycopg

DEFAULT_MAX_AGE = timedelta(hours=3)


@dataclass(frozen=True)
class Health:
    ok: bool
    message: str


def check_health(conn: psycopg.Connection, max_age: timedelta = DEFAULT_MAX_AGE) -> Health:
    """Sano si la última corrida exitosa terminó hace menos de ``max_age``.

    Una corrida ``skipped_unchanged`` también cuenta como exitosa: demuestra que se descargó y
    comparó el payload. La antigüedad se mide con el reloj de la base, no con el del cliente.
    """
    row = conn.execute(
        "SELECT id, status, now() - finished_at FROM combus.ingestion_run"
        " WHERE status IN ('succeeded', 'skipped_unchanged') AND finished_at IS NOT NULL"
        " ORDER BY finished_at DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return Health(False, "No hay ninguna corrida exitosa registrada")

    run_id, status, age = row
    description = f"última corrida exitosa: #{run_id} ({status}) hace {_format(age)}"
    if age > max_age:
        return Health(False, f"{description}; el máximo permitido es {_format(max_age)}")
    return Health(True, description)


def _format(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"
