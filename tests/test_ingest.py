import hashlib
import json
from typing import Any

import httpx
import psycopg
import pytest
import respx
from typer.testing import CliRunner

from combus import ingest as ingest_module
from combus.cli import app
from combus.cne.client import CneHttpError, StationsDownload
from combus.ingest import run_ingest
from tests.helpers import sample_raw, station

PE = "pe1510101"


def _download(data: object) -> StationsDownload:
    body = json.dumps(data, sort_keys=True).encode()
    return StationsDownload(sha256=hashlib.sha256(body).hexdigest(), data=json.loads(body))


def _run(conn: psycopg.Connection, raw: list[dict[str, Any]], **kwargs: bool) -> Any:
    return run_ingest(conn, lambda: _download(raw), **kwargs)


def _row(conn: psycopg.Connection, query: Any, *params: object) -> tuple[Any, ...]:
    row = conn.execute(query, params).fetchone()
    assert row is not None
    return row


def _run_row(conn: psycopg.Connection, run_id: int) -> dict[str, Any]:
    cur = conn.execute("SELECT * FROM combus.ingestion_run WHERE id = %s", (run_id,))
    row = cur.fetchone()
    assert row is not None and cur.description is not None
    return dict(zip([c.name for c in cur.description], row, strict=True))


def _count(conn: psycopg.Connection, where: Any = "true") -> int:
    return _row(conn, f"SELECT count(*) FROM combus.station WHERE {where}")[0]


def test_successful_run_is_recorded(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()

    result = _run(pipeline_conn, raw)

    assert result.status == "succeeded"
    assert result.errors == 0
    run = _run_row(pipeline_conn, result.run_id)
    assert run["status"] == "succeeded"
    assert run["finished_at"] is not None
    assert run["payload_sha256"] == _download(raw).sha256
    assert run["stations_seen"] == len(raw)
    assert run["stations_invalid"] == 0
    assert run["prices_upserted"] == sum(len(s.get("precios", {})) for s in raw)
    assert _count(pipeline_conn) == len(raw)


def test_unchanged_payload_is_skipped(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()
    _run(pipeline_conn, raw)

    result = _run(pipeline_conn, raw)

    assert result.status == "skipped_unchanged"
    assert result.counters is None
    run = _run_row(pipeline_conn, result.run_id)
    assert run["status"] == "skipped_unchanged"
    assert run["stations_seen"] is None


def test_reprocess_runs_even_if_payload_is_identical_and_changes_nothing(
    pipeline_conn: psycopg.Connection,
) -> None:
    raw = sample_raw()
    _run(pipeline_conn, raw)

    result = _run(pipeline_conn, raw, reprocess=True)

    assert result.status == "succeeded"
    assert result.counters is not None
    assert result.counters.prices_upserted == 0
    assert result.counters.stations_deactivated == 0


def test_changed_payload_is_processed(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()
    _run(pipeline_conn, raw)
    station(raw, PE)["precios"]["93"]["precio"] = "1999.000"

    result = _run(pipeline_conn, raw)

    assert result.status == "succeeded"
    assert result.counters is not None and result.counters.prices_upserted == 1


def test_fetch_failure_marks_run_failed_and_keeps_data(pipeline_conn: psycopg.Connection) -> None:
    _run(pipeline_conn, sample_raw())

    def failing() -> StationsDownload:
        raise CneHttpError("HTTP 503 del CNE")

    with pytest.raises(CneHttpError):
        run_ingest(pipeline_conn, failing)

    failed = _row(
        pipeline_conn,
        "SELECT id FROM combus.ingestion_run WHERE status = 'failed'",
    )[0]
    run = _run_row(pipeline_conn, failed)
    assert "CneHttpError" in run["error_message"] and "503" in run["error_message"]
    assert _count(pipeline_conn) == len(sample_raw())


def test_non_list_payload_fails_the_run(pipeline_conn: psycopg.Connection) -> None:
    with pytest.raises(Exception, match="lista"):
        run_ingest(pipeline_conn, lambda: _download({"data": []}))

    assert _row(pipeline_conn, "SELECT status FROM combus.ingestion_run")[0] == "failed"
    assert _count(pipeline_conn) == 0


def test_failure_during_load_rolls_back_data_and_issues(
    pipeline_conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_load = ingest_module.load

    def load_then_fail(*args: Any, **kwargs: Any) -> Any:
        real_load(*args, **kwargs)  # escribe de verdad...
        raise RuntimeError("fallo a mitad de la carga")  # ...y falla antes del commit

    monkeypatch.setattr(ingest_module, "load", load_then_fail)

    with pytest.raises(RuntimeError):
        _run(pipeline_conn, sample_raw())

    assert _count(pipeline_conn) == 0
    assert _row(pipeline_conn, "SELECT count(*) FROM combus.ingestion_error")[0] == 0
    assert _row(pipeline_conn, "SELECT status FROM combus.ingestion_run")[0] == "failed"


def test_contract_errors_are_recorded_and_the_rest_is_loaded(
    pipeline_conn: psycopg.Connection,
) -> None:
    raw = sample_raw()
    del raw[1]["ubicacion"]
    bad_code = raw[1]["codigo"].strip()

    result = _run(pipeline_conn, raw)

    assert result.status == "succeeded"
    assert result.errors == 1
    assert result.counters is not None and result.counters.stations_invalid == 1
    assert _count(pipeline_conn) == len(raw) - 1
    severity, code, detail = _row(
        pipeline_conn,
        "SELECT severity, station_code, detail FROM combus.ingestion_error WHERE run_id = %s",
        result.run_id,
    )
    assert (severity, code) == ("error", bad_code)
    assert detail.startswith("contrato: ") and "ubicacion" in detail


def test_station_with_invalid_row_is_not_deactivated(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()
    _run(pipeline_conn, raw)
    station(raw, PE)["precios"]["93"]["precio"] = "no-numerico"
    del station(raw, PE)["ubicacion"]

    result = _run(pipeline_conn, raw)

    assert result.counters is not None and result.counters.stations_deactivated == 0
    assert _count(pipeline_conn, "code = 'pe1510101' AND is_active") == 1


def test_warnings_and_normalization_errors_are_recorded(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()
    station(raw, PE)["ubicacion"]["latitud"] = "40.0"
    station(raw, PE)["precios"]["XYZ"] = station(raw, PE)["precios"]["93"]

    result = _run(pipeline_conn, raw)

    assert (result.errors, result.warnings) == (1, 1)
    rows = pipeline_conn.execute(
        "SELECT severity FROM combus.ingestion_error WHERE run_id = %s ORDER BY 1", (result.run_id,)
    ).fetchall()
    assert [r[0] for r in rows] == ["error", "warning"]


def test_unknown_station_missing_from_payload_is_deactivated(
    pipeline_conn: psycopg.Connection,
) -> None:
    raw = sample_raw()
    _run(pipeline_conn, raw)

    result = _run(pipeline_conn, [s for s in raw if s["codigo"].strip() != PE])

    assert result.counters is not None and result.counters.stations_deactivated == 1
    assert _count(pipeline_conn, "NOT is_active") == 1


# ── Comando `combus ingest` ──────────────────────────────────────────────────


@pytest.fixture
def cli_env(db_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from combus.db import connect
    from combus.migrate import migrate

    with connect(db_url) as conn:
        migrate(conn)
    for key, value in {
        "DATABASE_URL": db_url,
        "CNE_BASE_URL": "https://cne.test",
        "CNE_LOGIN_PATH": "/login",
        "CNE_STATIONS_PATH": "/stations",
        "CNE_EMAIL": "user@example.test",
        "CNE_PASSWORD": "secret",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.chdir("/")  # evita leer un .env local


def test_cli_ingest_end_to_end(cli_env: None, respx_mock: respx.MockRouter) -> None:
    raw = sample_raw()
    respx_mock.post("https://cne.test/login").mock(
        return_value=httpx.Response(200, json={"token": "t"})
    )
    respx_mock.get("https://cne.test/stations").mock(return_value=httpx.Response(200, json=raw))
    runner = CliRunner()

    first = runner.invoke(app, ["ingest"])
    second = runner.invoke(app, ["ingest"])
    third = runner.invoke(app, ["ingest", "--reprocess"])

    assert first.exit_code == 0, first.output
    assert f"{len(raw)} estaciones" in first.stdout
    assert "sin cambios" in second.stdout
    assert third.exit_code == 0 and "0 desactivadas" in third.stdout


def test_cli_ingest_reports_failure_with_exit_code_1(
    cli_env: None, respx_mock: respx.MockRouter
) -> None:
    respx_mock.post("https://cne.test/login").mock(return_value=httpx.Response(401))

    result = CliRunner().invoke(app, ["ingest"])

    assert result.exit_code == 1
    assert "Ingesta fallida" in result.output
    assert "secret" not in result.output
