import psycopg


def connect(url: str) -> psycopg.Connection:
    """Conexión en autocommit: cada transacción se abre de forma explícita con ``transaction()``."""
    return psycopg.connect(url, autocommit=True)
