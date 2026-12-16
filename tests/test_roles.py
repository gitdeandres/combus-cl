import uuid
from collections.abc import Iterator
from typing import LiteralString, cast

import psycopg
import psycopg.conninfo
import pytest
from psycopg import sql

from combus.db import connect
from combus.health import check_health
from combus.ingest import run_ingest
from combus.migrate import DEFAULT_DB_DIR, migrate
from tests.helpers import sample_raw
from tests.test_ingest import _download  # pyright: ignore[reportPrivateUsage]

PREREQUISITES = DEFAULT_DB_DIR / "prerequisites.sql"


@pytest.fixture
def app_url(db_url: str) -> Iterator[str]:
    """Rol sin privilegios, preparado como lo deja `db/bootstrap.sql` en producción."""
    role = f"combus_role_{uuid.uuid4().hex[:10]}"
    ident = sql.Identifier(role)
    with psycopg.connect(db_url, autocommit=True) as admin:
        admin.execute(cast(LiteralString, PREREQUISITES.read_text(encoding="utf-8")))
        admin.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD 'pw' NOSUPERUSER NOCREATEDB NOCREATEROLE"
            ).format(ident)
        )
        admin.execute(sql.SQL("GRANT USAGE ON SCHEMA extensions TO {}").format(ident))
        admin.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA combus TO {}").format(ident))
        try:
            yield psycopg.conninfo.make_conninfo(db_url, user=role, password="pw")
        finally:
            admin.execute(sql.SQL("DROP OWNED BY {}").format(ident))
            admin.execute(sql.SQL("DROP ROLE {}").format(ident))


def test_unprivileged_role_can_migrate_ingest_and_check_health(app_url: str) -> None:
    with connect(app_url) as conn:
        who = conn.execute(
            "SELECT current_user, r.rolsuper, r.rolcreaterole, r.rolbypassrls"
            " FROM pg_roles r WHERE r.rolname = current_user"
        ).fetchone()
        assert who is not None and not any(who[1:])  # ni superusuario ni nada elevado

        assert migrate(conn).initialized is True
        assert migrate(conn).initialized is False

        result = run_ingest(conn, lambda: _download(sample_raw()))

        assert result.status == "succeeded"
        assert check_health(conn).ok
        owners = conn.execute(
            "SELECT DISTINCT tableowner FROM pg_tables WHERE schemaname = 'combus'"
        ).fetchall()
        assert owners == [(who[0],)]  # propietario de sus tablas: no está sujeto a RLS


def test_unprivileged_role_cannot_create_roles_or_schemas(app_url: str) -> None:
    with connect(app_url) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE ROLE intruso")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE SCHEMA otro")
