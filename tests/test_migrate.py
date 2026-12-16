import shutil
from pathlib import Path
from typing import LiteralString

import psycopg
import pytest
from typer.testing import CliRunner

from combus.cli import app
from combus.migrate import DEFAULT_DB_DIR, migrate

EXPECTED_TABLES = {
    "region",
    "commune",
    "brand",
    "service",
    "fuel_type",
    "station",
    "station_service",
    "station_charger",
    "station_price",
    "station_price_history",
    "ingestion_run",
    "ingestion_error",
    "schema_migration",
}


def _scalar(conn: psycopg.Connection, query: LiteralString) -> object:
    row = conn.execute(query).fetchone()
    assert row is not None
    return row[0]


@pytest.fixture
def db_dir(tmp_path: Path) -> Path:
    shutil.copy(DEFAULT_DB_DIR / "prerequisites.sql", tmp_path / "prerequisites.sql")
    shutil.copy(DEFAULT_DB_DIR / "schema.sql", tmp_path / "schema.sql")
    shutil.copy(DEFAULT_DB_DIR / "seed.sql", tmp_path / "seed.sql")
    (tmp_path / "migrations").mkdir()
    return tmp_path


def test_migrate_creates_structure_on_empty_database(conn: psycopg.Connection) -> None:
    result = migrate(conn)

    assert result.initialized is True
    tables = {
        r[0]
        for r in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'combus'"
        ).fetchall()
    }
    assert tables == EXPECTED_TABLES
    assert _scalar(conn, "SELECT to_regclass('combus.v_station_price') IS NOT NULL") is True
    assert _scalar(conn, "SELECT count(*) FROM combus.fuel_type") == 7


def test_all_tables_have_row_level_security(conn: psycopg.Connection) -> None:
    migrate(conn)

    without_rls = conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'combus' AND NOT rowsecurity"
    ).fetchall()
    assert without_rls == []


def test_migrate_is_idempotent(conn: psycopg.Connection) -> None:
    migrate(conn)
    result = migrate(conn)

    assert result.initialized is False
    assert result.applied == []
    assert _scalar(conn, "SELECT count(*) FROM combus.fuel_type") == 7


def test_existing_migrations_are_baselined_on_fresh_database(
    conn: psycopg.Connection, db_dir: Path
) -> None:
    (db_dir / "migrations" / "0001_noop.sql").write_text("CREATE TABLE combus.never_run (id int);")

    result = migrate(conn, db_dir)

    assert result.applied == []
    names = [r[0] for r in conn.execute("SELECT name FROM combus.schema_migration").fetchall()]
    assert names == ["0001_noop.sql"]
    assert _scalar(conn, "SELECT to_regclass('combus.never_run') IS NULL") is True


def test_pending_migration_is_applied_once(conn: psycopg.Connection, db_dir: Path) -> None:
    migrate(conn, db_dir)
    (db_dir / "migrations" / "0001_extra.sql").write_text("CREATE TABLE extra (id int);")

    first = migrate(conn, db_dir)
    second = migrate(conn, db_dir)

    assert first.applied == ["0001_extra.sql"]
    assert second.applied == []
    assert _scalar(conn, "SELECT to_regclass('combus.extra') IS NOT NULL") is True


def test_failing_migration_rolls_back_everything(conn: psycopg.Connection, db_dir: Path) -> None:
    migrate(conn, db_dir)
    (db_dir / "migrations" / "0001_ok.sql").write_text("CREATE TABLE ok_table (id int);")
    (db_dir / "migrations" / "0002_bad.sql").write_text("SELECT * FROM table_that_does_not_exist;")

    with pytest.raises(psycopg.errors.UndefinedTable):
        migrate(conn, db_dir)

    assert _scalar(conn, "SELECT to_regclass('combus.ok_table') IS NULL") is True
    assert _scalar(conn, "SELECT count(*) FROM combus.schema_migration") == 0


def test_cli_migrate(db_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", db_url)
    runner = CliRunner()

    first = runner.invoke(app, ["migrate"])
    second = runner.invoke(app, ["migrate"])

    assert first.exit_code == 0, first.output
    assert "inicializada" in first.stdout
    assert second.exit_code == 0, second.output
    assert "al día" in second.stdout
