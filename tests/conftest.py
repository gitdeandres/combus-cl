import os
import uuid
from collections.abc import Iterator

import psycopg
import psycopg.conninfo
import pytest
from psycopg import sql


@pytest.fixture
def db_url() -> Iterator[str]:
    """Base de datos vacía y exclusiva para el test, en el servidor de TEST_DATABASE_URL."""
    admin_url = os.environ.get("TEST_DATABASE_URL")
    if not admin_url:
        if os.environ.get("CI"):
            pytest.fail("TEST_DATABASE_URL no está definida en CI")
        pytest.skip("TEST_DATABASE_URL no definida: se omiten los tests con Postgres")

    name = f"combus_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            yield psycopg.conninfo.make_conninfo(admin_url, dbname=name)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def conn(db_url: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(db_url) as connection:
        yield connection


@pytest.fixture
def pipeline_conn(db_url: str) -> Iterator[psycopg.Connection]:
    """Conexión en autocommit sobre una base ya migrada, como la usa el pipeline."""
    from combus.db import connect
    from combus.migrate import migrate

    with connect(db_url) as connection:
        migrate(connection)
        yield connection
