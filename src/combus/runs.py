"""Bitácora de corridas (``ingestion_run`` e ``ingestion_error``)."""

from collections.abc import Sequence
from dataclasses import dataclass

import psycopg

from combus.normalize import Issue

MAX_ERROR_MESSAGE = 1000


@dataclass(frozen=True)
class RunCounters:
    stations_seen: int
    stations_invalid: int
    stations_deactivated: int
    prices_upserted: int
    prices_changed: int


def start_run(conn: psycopg.Connection) -> int:
    row = conn.execute("INSERT INTO combus.ingestion_run DEFAULT VALUES RETURNING id").fetchone()
    assert row is not None
    return row[0]


def last_succeeded_hash(conn: psycopg.Connection) -> str | None:
    row = conn.execute(
        "SELECT payload_sha256 FROM combus.ingestion_run"
        " WHERE status = 'succeeded' AND payload_sha256 IS NOT NULL"
        " ORDER BY started_at DESC, id DESC LIMIT 1"
    ).fetchone()
    return row[0] if row else None


def last_succeeded_stations(conn: psycopg.Connection) -> int | None:
    row = conn.execute(
        "SELECT stations_seen FROM combus.ingestion_run"
        " WHERE status = 'succeeded' AND stations_seen IS NOT NULL"
        " ORDER BY started_at DESC, id DESC LIMIT 1"
    ).fetchone()
    return row[0] if row else None


def record_issues(conn: psycopg.Connection, run_id: int, issues: Sequence[Issue]) -> None:
    if not issues:
        return
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO combus.ingestion_error (run_id, station_code, severity, detail)"
            " VALUES (%s, %s, %s, %s)",
            [(run_id, i.station_code, i.severity, i.detail) for i in issues],
        )


def finish_run(
    conn: psycopg.Connection,
    run_id: int,
    status: str,
    *,
    sha256: str | None = None,
    counters: RunCounters | None = None,
    error_message: str | None = None,
) -> None:
    conn.execute(
        "UPDATE combus.ingestion_run SET finished_at = now(), status = %s::combus.run_status,"
        " payload_sha256 = %s, stations_seen = %s, stations_invalid = %s,"
        " stations_deactivated = %s, prices_upserted = %s, prices_changed = %s,"
        " error_message = %s WHERE id = %s",
        (
            status,
            sha256,
            counters.stations_seen if counters else None,
            counters.stations_invalid if counters else None,
            counters.stations_deactivated if counters else None,
            counters.prices_upserted if counters else None,
            counters.prices_changed if counters else None,
            error_message[:MAX_ERROR_MESSAGE] if error_message else None,
            run_id,
        ),
    )
