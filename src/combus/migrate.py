from dataclasses import dataclass, field
from pathlib import Path
from typing import LiteralString, cast

import psycopg

DEFAULT_DB_DIR = Path(__file__).resolve().parents[2] / "db"

_ADVISORY_LOCK_KEY = 7_283_001
_SEARCH_PATH = "SET LOCAL search_path = combus, extensions, public"


@dataclass(frozen=True)
class MigrationResult:
    initialized: bool
    applied: list[str] = field(default_factory=list[str])


def migrate(conn: psycopg.Connection, db_dir: Path = DEFAULT_DB_DIR) -> MigrationResult:
    """Deja la base al día, en una sola transacción.

    - Base vacía: aplica ``schema.sql`` (estado final) y marca como aplicadas todas las
      migraciones existentes, porque ya están reflejadas en él. Si faltan el schema ``combus``
      o PostGIS, antes aplica ``prerequisites.sql``.
    - Base inicializada: aplica en orden las migraciones numeradas pendientes.
    - En ambos casos aplica ``seed.sql``, que es idempotente.
    """
    files = sorted((db_dir / "migrations").glob("*.sql"))
    prerequisites_sql = (db_dir / "prerequisites.sql").read_text(encoding="utf-8")
    schema_sql = (db_dir / "schema.sql").read_text(encoding="utf-8")
    seed_sql = (db_dir / "seed.sql").read_text(encoding="utf-8")

    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_ADVISORY_LOCK_KEY,))
        row = conn.execute("SELECT to_regclass('combus.schema_migration') IS NOT NULL").fetchone()
        assert row is not None
        initialized: bool = row[0]

        applied: list[str] = []
        if not initialized:
            if not _prerequisites_ready(conn):
                # Requiere privilegios (CREATE SCHEMA / CREATE EXTENSION). En producción lo
                # deja listo `db/bootstrap.sql`; en local corre como administrador.
                _run_script(conn, prerequisites_sql)
            _run_script(conn, schema_sql)
            conn.execute(_SEARCH_PATH)
            for f in files:
                _record(conn, f.name)
        else:
            conn.execute(_SEARCH_PATH)
            done = {r[0] for r in conn.execute("SELECT name FROM combus.schema_migration")}
            for f in files:
                if f.name in done:
                    continue
                _run_script(conn, f.read_text(encoding="utf-8"))
                _record(conn, f.name)
                applied.append(f.name)

        _run_script(conn, seed_sql)

    return MigrationResult(initialized=not initialized, applied=applied)


def _prerequisites_ready(conn: psycopg.Connection) -> bool:
    row = conn.execute(
        "SELECT to_regnamespace('combus') IS NOT NULL"
        " AND EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'postgis')"
    ).fetchone()
    assert row is not None
    return row[0]


def _record(conn: psycopg.Connection, name: str) -> None:
    conn.execute("INSERT INTO combus.schema_migration (name) VALUES (%s)", (name,))


def _run_script(conn: psycopg.Connection, script: str) -> None:
    # psycopg exige LiteralString para prevenir inyección SQL. Estos scripts provienen de
    # archivos versionados del repositorio (db/), no de entrada externa.
    conn.execute(cast(LiteralString, script))
