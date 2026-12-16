"""Carga idempotente de los datos normalizados (diseño §7).

Usa tablas temporales + ``COPY`` y upserts que solo escriben las filas que cambian: cargar
dos veces el mismo payload no modifica nada, salvo ``station.last_seen_at``.
Debe ejecutarse dentro de una transacción abierta por quien la llama.
"""

from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal

import psycopg
from psycopg import sql

from combus.normalize import ChargerRow, NormalizedData

_SEARCH_PATH = "SET LOCAL search_path = combus, extensions, public"

_STAGING = """
CREATE TEMP TABLE stg_region  (code CHAR(2), name TEXT) ON COMMIT DROP;
CREATE TEMP TABLE stg_commune (code CHAR(5), region_code CHAR(2), name TEXT) ON COMMIT DROP;
CREATE TEMP TABLE stg_brand   (name TEXT, logo_url TEXT) ON COMMIT DROP;
CREATE TEMP TABLE stg_service (name TEXT) ON COMMIT DROP;
CREATE TEMP TABLE stg_station (
  code TEXT, brand_name TEXT, commune_code CHAR(5), address TEXT,
  latitude NUMERIC(10,7), longitude NUMERIC(10,7), in_maintenance BOOLEAN, opening_hours TEXT
) ON COMMIT DROP;
CREATE TEMP TABLE stg_station_service (station_code TEXT, service_name TEXT) ON COMMIT DROP;
CREATE TEMP TABLE stg_price (
  station_code TEXT, fuel_code TEXT, service_mode service_mode,
  price NUMERIC(10,3), source_updated_at TIMESTAMPTZ, raw_fuel_code TEXT
) ON COMMIT DROP;
"""

_UPSERT_STATION = """
INSERT INTO station (code, brand_id, commune_code, address, latitude, longitude,
                     in_maintenance, opening_hours, is_active, last_seen_at)
SELECT s.code, b.id, s.commune_code, s.address, s.latitude, s.longitude,
       s.in_maintenance, s.opening_hours, true, now()
FROM stg_station s JOIN brand b ON b.name = s.brand_name
ON CONFLICT (code) DO UPDATE SET
  brand_id       = EXCLUDED.brand_id,
  commune_code   = EXCLUDED.commune_code,
  address        = EXCLUDED.address,
  latitude       = EXCLUDED.latitude,
  longitude      = EXCLUDED.longitude,
  in_maintenance = EXCLUDED.in_maintenance,
  opening_hours  = EXCLUDED.opening_hours,
  is_active      = true,
  last_seen_at   = now(),
  updated_at     = CASE WHEN (station.brand_id, station.commune_code, station.address,
                              station.latitude, station.longitude, station.in_maintenance,
                              station.opening_hours, station.is_active)
                        IS DISTINCT FROM
                            (EXCLUDED.brand_id, EXCLUDED.commune_code, EXCLUDED.address,
                              EXCLUDED.latitude, EXCLUDED.longitude, EXCLUDED.in_maintenance,
                              EXCLUDED.opening_hours, true)
                   THEN now() ELSE station.updated_at END
"""

_UPSERT_PRICE = """
INSERT INTO station_price (station_code, fuel_code, service_mode, price,
                           source_updated_at, raw_fuel_code)
SELECT station_code, fuel_code, service_mode, price, source_updated_at, raw_fuel_code
FROM stg_price
ON CONFLICT (station_code, fuel_code, service_mode) DO UPDATE SET
  price = EXCLUDED.price,
  source_updated_at = EXCLUDED.source_updated_at,
  raw_fuel_code = EXCLUDED.raw_fuel_code
WHERE (station_price.price, station_price.source_updated_at, station_price.raw_fuel_code)
      IS DISTINCT FROM (EXCLUDED.price, EXCLUDED.source_updated_at, EXCLUDED.raw_fuel_code)
"""


# Se ejecuta ANTES de actualizar station_price: compara contra el precio vigente. Registra una fila
# cuando la serie es nueva, cuando cambió el precio o la fecha de la fuente, o cuando la serie aún
# no tiene historial (lo siembra). Si el origen corrige el precio sin cambiar la fecha, la fila de
# esa fecha se actualiza para que el historial no contradiga al precio vigente.
_INSERT_HISTORY = """
INSERT INTO station_price_history (station_code, fuel_code, service_mode, price, source_updated_at)
SELECT s.station_code, s.fuel_code, s.service_mode, s.price, s.source_updated_at
FROM stg_price s
LEFT JOIN station_price p
  ON p.station_code = s.station_code AND p.fuel_code = s.fuel_code
 AND p.service_mode = s.service_mode
WHERE p.station_code IS NULL
   OR (p.price, p.source_updated_at) IS DISTINCT FROM (s.price, s.source_updated_at)
   OR NOT EXISTS (SELECT 1 FROM station_price_history h
                  WHERE h.station_code = s.station_code AND h.fuel_code = s.fuel_code
                    AND h.service_mode = s.service_mode)
ON CONFLICT (station_code, fuel_code, service_mode, source_updated_at) DO UPDATE
  SET price = EXCLUDED.price
  WHERE station_price_history.price IS DISTINCT FROM EXCLUDED.price
"""


@dataclass(frozen=True)
class LoadCounters:
    stations_seen: int
    stations_deactivated: int
    prices_upserted: int
    prices_deleted: int
    history_rows: int


def load(
    conn: psycopg.Connection, data: NormalizedData, keep_active: Collection[str] = ()
) -> LoadCounters:
    """Carga ``data``. Las estaciones de ``keep_active`` no se desactivan aunque falten.

    ``keep_active`` son las estaciones cuya fila vino inválida en esta corrida: no se sabe si
    siguen existiendo, así que no se las trata como desaparecidas.
    """
    conn.execute(_SEARCH_PATH)
    conn.execute(_STAGING)

    _copy(conn, "stg_region", ("code", "name"), data.regions.items())
    _copy(
        conn,
        "stg_commune",
        ("code", "region_code", "name"),
        ((code, region, name) for code, (region, name) in data.communes.items()),
    )
    _copy(conn, "stg_brand", ("name", "logo_url"), data.brands.items())
    _copy(conn, "stg_service", ("name",), ((name,) for name in data.services))
    _copy(
        conn,
        "stg_station",
        (
            "code",
            "brand_name",
            "commune_code",
            "address",
            "latitude",
            "longitude",
            "in_maintenance",
            "opening_hours",
        ),
        (
            (
                s.code,
                s.brand_name,
                s.commune_code,
                s.address,
                s.latitude,
                s.longitude,
                s.in_maintenance,
                s.opening_hours,
            )
            for s in data.stations
        ),
    )
    _copy(conn, "stg_station_service", ("station_code", "service_name"), data.station_services)
    _copy(
        conn,
        "stg_price",
        (
            "station_code",
            "fuel_code",
            "service_mode",
            "price",
            "source_updated_at",
            "raw_fuel_code",
        ),
        (
            (
                p.station_code,
                p.fuel_code,
                p.service_mode,
                p.price,
                p.source_updated_at,
                p.raw_fuel_code,
            )
            for p in data.prices
        ),
    )

    conn.execute(
        "INSERT INTO region (code, name) SELECT code, name FROM stg_region"
        " ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name"
        " WHERE region.name IS DISTINCT FROM EXCLUDED.name"
    )
    conn.execute(
        "INSERT INTO commune (code, region_code, name) SELECT code, region_code, name"
        " FROM stg_commune ON CONFLICT (code) DO UPDATE"
        " SET region_code = EXCLUDED.region_code, name = EXCLUDED.name"
        " WHERE (commune.region_code, commune.name)"
        " IS DISTINCT FROM (EXCLUDED.region_code, EXCLUDED.name)"
    )
    # Un logo nulo no borra uno existente.
    conn.execute(
        "INSERT INTO brand (name, logo_url) SELECT name, logo_url FROM stg_brand"
        " ON CONFLICT (name) DO UPDATE SET logo_url = COALESCE(EXCLUDED.logo_url, brand.logo_url)"
        " WHERE brand.logo_url IS DISTINCT FROM COALESCE(EXCLUDED.logo_url, brand.logo_url)"
    )
    conn.execute("INSERT INTO service (name) SELECT name FROM stg_service ON CONFLICT DO NOTHING")
    conn.execute(_UPSERT_STATION)

    _sync_station_services(conn)
    _sync_chargers(conn, data)

    history_rows = conn.execute(_INSERT_HISTORY).rowcount
    prices_upserted = conn.execute(_UPSERT_PRICE).rowcount
    prices_deleted = conn.execute(
        "DELETE FROM station_price p USING stg_station s WHERE p.station_code = s.code"
        " AND NOT EXISTS (SELECT 1 FROM stg_price x WHERE x.station_code = p.station_code"
        " AND x.fuel_code = p.fuel_code AND x.service_mode = p.service_mode)"
    ).rowcount

    deactivated = conn.execute(
        "UPDATE station SET is_active = false, updated_at = now() WHERE is_active"
        " AND NOT EXISTS (SELECT 1 FROM stg_station s WHERE s.code = station.code)"
        " AND code <> ALL(%s)",
        (list(keep_active),),
    ).rowcount

    return LoadCounters(
        len(data.stations), deactivated, prices_upserted, prices_deleted, history_rows
    )


def _copy(
    conn: psycopg.Connection, table: str, columns: Sequence[str], rows: Iterable[Sequence[object]]
) -> None:
    statement = sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.Identifier(table), sql.SQL(", ").join(sql.Identifier(c) for c in columns)
    )
    with conn.cursor() as cur, cur.copy(statement) as copy:
        for row in rows:
            copy.write_row(row)


def _sync_station_services(conn: psycopg.Connection) -> None:
    conn.execute(
        "DELETE FROM station_service ss USING stg_station s WHERE ss.station_code = s.code"
        " AND NOT EXISTS (SELECT 1 FROM stg_station_service x JOIN service sv"
        " ON sv.name = x.service_name WHERE x.station_code = ss.station_code"
        " AND sv.id = ss.service_id)"
    )
    conn.execute(
        "INSERT INTO station_service (station_code, service_id)"
        " SELECT x.station_code, sv.id FROM stg_station_service x"
        " JOIN service sv ON sv.name = x.service_name ON CONFLICT DO NOTHING"
    )


type _ChargerKey = tuple[bool | None, str, str, Decimal, int]


def _sync_chargers(conn: psycopg.Connection, data: NormalizedData) -> None:
    """Reemplaza los puntos de carga solo de las estaciones cuyo conjunto cambió.

    Los cargadores no tienen identificador en el origen; comparar por contenido evita
    regenerar los ``id`` en cada corrida.
    """
    codes = [s.code for s in data.stations]
    new = _group(data.chargers)
    existing: dict[str, Counter[_ChargerKey]] = {}
    for code, cable, current, connector, power, count in conn.execute(
        "SELECT station_code, has_cable, current_type, connector_type, power_kw, connector_count"
        " FROM station_charger WHERE station_code = ANY(%s)",
        (codes,),
    ):
        existing.setdefault(code, Counter())[(cable, current, connector, power, count)] += 1

    changed = [c for c in codes if new.get(c, Counter()) != existing.get(c, Counter())]
    if not changed:
        return
    conn.execute("DELETE FROM station_charger WHERE station_code = ANY(%s)", (changed,))
    changed_set = set(changed)
    rows = [
        (c.station_code, *_charger_key(c)) for c in data.chargers if c.station_code in changed_set
    ]
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO station_charger (station_code, has_cable, current_type,"
            " connector_type, power_kw, connector_count) VALUES (%s, %s, %s, %s, %s, %s)",
            rows,
        )


def _group(chargers: Iterable[ChargerRow]) -> dict[str, Counter[_ChargerKey]]:
    grouped: dict[str, Counter[_ChargerKey]] = {}
    for c in chargers:
        grouped.setdefault(c.station_code, Counter())[_charger_key(c)] += 1
    return grouped


def _charger_key(c: ChargerRow) -> _ChargerKey:
    return (c.has_cable, c.current_type, c.connector_type, c.power_kw, c.connector_count)
