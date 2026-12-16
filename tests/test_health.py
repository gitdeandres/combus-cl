from datetime import timedelta

import psycopg
import pytest
from typer.testing import CliRunner

from combus.cli import app
from combus.health import check_health


def _insert_run(conn: psycopg.Connection, status: str, age: str) -> None:
    conn.execute(
        "INSERT INTO combus.ingestion_run (status, started_at, finished_at)"
        " VALUES (%s::combus.run_status, now() - %s::interval, now() - %s::interval)",
        (status, age, age),
    )


def test_unhealthy_without_any_successful_run(pipeline_conn: psycopg.Connection) -> None:
    _insert_run(pipeline_conn, "failed", "5 minutes")

    result = check_health(pipeline_conn)

    assert not result.ok
    assert "ninguna corrida exitosa" in result.message


def test_healthy_with_a_recent_successful_run(pipeline_conn: psycopg.Connection) -> None:
    _insert_run(pipeline_conn, "succeeded", "20 minutes")

    result = check_health(pipeline_conn)

    assert result.ok
    assert "(succeeded)" in result.message and "20 min" in result.message


def test_skipped_unchanged_counts_as_success(pipeline_conn: psycopg.Connection) -> None:
    _insert_run(pipeline_conn, "skipped_unchanged", "10 minutes")

    assert check_health(pipeline_conn).ok


def test_unhealthy_when_last_success_is_too_old(pipeline_conn: psycopg.Connection) -> None:
    _insert_run(pipeline_conn, "succeeded", "4 hours")
    _insert_run(pipeline_conn, "failed", "1 minute")  # los fallos recientes no la rejuvenecen

    result = check_health(pipeline_conn)

    assert not result.ok
    assert "4 h" in result.message and "3 h" in result.message


def test_custom_max_age(pipeline_conn: psycopg.Connection) -> None:
    _insert_run(pipeline_conn, "succeeded", "90 minutes")

    assert not check_health(pipeline_conn, timedelta(hours=1)).ok
    assert check_health(pipeline_conn, timedelta(hours=2)).ok


def test_cli_health_exit_codes(db_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from combus.db import connect
    from combus.migrate import migrate

    with connect(db_url) as conn:
        migrate(conn)
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.chdir("/")
        runner = CliRunner()

        assert runner.invoke(app, ["health"]).exit_code == 1

        _insert_run(conn, "succeeded", "5 minutes")
        ok = runner.invoke(app, ["health"])
        assert ok.exit_code == 0 and ok.stdout.startswith("OK: ")

        stale = runner.invoke(app, ["health", "--max-age-hours", "0.01"])
        assert stale.exit_code == 1


def test_cli_hides_connection_details(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql://user.secretref:pw@db.host-que-no-debe-salir.test:1/postgres"
    )
    monkeypatch.chdir("/")

    result = CliRunner().invoke(app, ["health"])

    assert result.exit_code == 1
    assert "OperationalError" in result.output
    assert "host-que-no-debe-salir" not in result.output
    assert "secretref" not in result.output
