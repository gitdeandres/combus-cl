from typing import Any, LiteralString

import psycopg
import pytest
from psycopg import sql

from combus.cne.models import parse_stations
from combus.load import LoadCounters, load
from combus.normalize import NormalizedData, StationRow, normalize
from tests.helpers import FUELS, price, sample_raw, station

TABLES: dict[str, LiteralString] = {
    "region": "code",
    "commune": "code",
    "brand": "name",
    "service": "name",
    "station_service": "station_code, service_id",
    "station_charger": "id",
    "station_price": "station_code, fuel_code, service_mode",
    "station_price_history": "station_code, fuel_code, service_mode, source_updated_at",
}
STATION_COLUMNS: LiteralString = (
    "code, brand_id, commune_code, address, latitude, longitude, in_maintenance,"
    " opening_hours, is_active, created_at, updated_at"
)
PE = "pe1510101"
CO = "co210112"


def _normalized(raw: list[dict[str, Any]]) -> NormalizedData:
    parsed = parse_stations(raw)
    assert parsed.errors == []
    return normalize(parsed.stations, FUELS)


def _load(
    conn: psycopg.Connection, raw: list[dict[str, Any]], keep_active: tuple[str, ...] = ()
) -> LoadCounters:
    with conn.transaction():
        return load(conn, _normalized(raw), keep_active)


def _snapshot(conn: psycopg.Connection) -> dict[str, list[tuple[Any, ...]]]:
    """Contenido de las tablas de datos, sin ``last_seen_at`` (que cambia en cada corrida)."""
    snap: dict[str, list[tuple[Any, ...]]] = {}
    for table, order in TABLES.items():
        query = sql.SQL("SELECT * FROM combus.{} ORDER BY {}").format(
            sql.Identifier(table), sql.SQL(order)
        )
        snap[table] = conn.execute(query).fetchall()
    snap["station"] = conn.execute(
        sql.SQL("SELECT {} FROM combus.station ORDER BY code").format(sql.SQL(STATION_COLUMNS))
    ).fetchall()
    return snap


def _scalar(conn: psycopg.Connection, query: LiteralString, *params: object) -> Any:
    row = conn.execute(query, params).fetchone()
    assert row is not None
    return row[0]


def _prices_of(conn: psycopg.Connection, code: str) -> int:
    return _scalar(conn, "SELECT count(*) FROM combus.station_price WHERE station_code = %s", code)


def _count(conn: psycopg.Connection, table: sql.Identifier) -> int:
    query = sql.SQL("SELECT count(*) FROM combus.{}").format(table)
    row = conn.execute(query).fetchone()
    assert row is not None
    return row[0]


def _active(conn: psycopg.Connection, code: str) -> bool:
    return _scalar(conn, "SELECT is_active FROM combus.station WHERE code = %s", code)


def _updated_at(conn: psycopg.Connection, code: str) -> Any:
    return _scalar(conn, "SELECT updated_at FROM combus.station WHERE code = %s", code)


def _charger_ids(conn: psycopg.Connection) -> dict[str, list[int]]:
    rows = conn.execute(
        "SELECT station_code, array_agg(id ORDER BY id) FROM combus.station_charger GROUP BY 1"
    )
    return {code: ids for code, ids in rows}


def _n(conn: psycopg.Connection, table: str) -> int:
    return _count(conn, sql.Identifier(table))


def test_first_load_populates_everything(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()
    expected_prices = sum(len(s.get("precios", {})) for s in raw)

    counters = _load(pipeline_conn, raw)

    assert counters == LoadCounters(len(raw), 0, expected_prices, 0, expected_prices)
    assert _n(pipeline_conn, "station") == len(raw)
    assert _n(pipeline_conn, "station_price") == expected_prices
    assert _n(pipeline_conn, "station_charger") > 0
    assert _n(pipeline_conn, "station_service") > 0
    assert _scalar(pipeline_conn, "SELECT count(*) FROM combus.station WHERE geog IS NOT NULL") > 0


def test_second_load_of_same_payload_changes_nothing(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()
    _load(pipeline_conn, raw)
    before = _snapshot(pipeline_conn)

    counters = _load(pipeline_conn, raw)

    assert counters == LoadCounters(len(raw), 0, 0, 0, 0)
    assert _snapshot(pipeline_conn) == before  # incluye ids de cargadores y updated_at


def test_last_seen_at_is_refreshed_on_every_load(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()
    _load(pipeline_conn, raw)
    first = _scalar(pipeline_conn, "SELECT min(last_seen_at) FROM combus.station")

    _load(pipeline_conn, raw)

    assert _scalar(pipeline_conn, "SELECT min(last_seen_at) FROM combus.station") > first


def test_price_change_updates_only_that_row(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()
    _load(pipeline_conn, raw)
    station(raw, PE)["precios"]["93"]["precio"] = "1999.000"

    counters = _load(pipeline_conn, raw)

    assert counters.prices_upserted == 1
    stored = _scalar(
        pipeline_conn,
        "SELECT price FROM combus.station_price"
        " WHERE station_code = %s AND fuel_code = '93' AND service_mode = 'assisted'",
        PE,
    )
    assert stored == pytest.approx(1999)


def test_removed_price_series_is_deleted(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()
    _load(pipeline_conn, raw)
    del station(raw, PE)["precios"]["A93"]

    counters = _load(pipeline_conn, raw)

    assert counters.prices_deleted == 1
    remaining = _scalar(
        pipeline_conn,
        "SELECT count(*) FROM combus.station_price"
        " WHERE station_code = %s AND raw_fuel_code = 'A93'",
        PE,
    )
    assert remaining == 0


def test_missing_station_is_deactivated_not_deleted_and_reactivated(
    pipeline_conn: psycopg.Connection,
) -> None:
    raw = sample_raw()
    _load(pipeline_conn, raw)
    gone = station(raw, PE)

    counters = _load(pipeline_conn, [s for s in raw if s is not gone])

    assert counters.stations_deactivated == 1
    assert _active(pipeline_conn, PE) is False
    assert _prices_of(pipeline_conn, PE) > 0  # el histórico de la estación no se pierde

    _load(pipeline_conn, raw)

    assert _active(pipeline_conn, PE) is True


def test_keep_active_protects_stations_with_invalid_rows(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()
    _load(pipeline_conn, raw)

    counters = _load(
        pipeline_conn, [s for s in raw if s["codigo"].strip() != PE], keep_active=(PE,)
    )

    assert counters.stations_deactivated == 0
    assert _active(pipeline_conn, PE) is True


def test_services_are_synchronized(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()
    st = station(raw, PE)
    st["servicios"] = {"Baño público": True, "Farmacia": True}
    _load(pipeline_conn, raw)

    st["servicios"] = {"Baño público": True, "Duchas": True}
    _load(pipeline_conn, raw)

    rows = pipeline_conn.execute(
        "SELECT sv.name FROM combus.station_service ss JOIN combus.service sv"
        " ON sv.id = ss.service_id WHERE ss.station_code = %s ORDER BY 1",
        (PE,),
    )
    assert [r[0] for r in rows] == ["Baño público", "Duchas"]


def test_chargers_are_replaced_only_for_stations_that_changed(
    pipeline_conn: psycopg.Connection,
) -> None:
    raw = sample_raw()
    _load(pipeline_conn, raw)
    before = _charger_ids(pipeline_conn)
    station(raw, CO)["punto_electrico"][0]["potencia_unitaria_kw"] = 999

    _load(pipeline_conn, raw)

    after = _charger_ids(pipeline_conn)
    assert after[CO] != before[CO]
    assert {k: v for k, v in after.items() if k != CO} == {
        k: v for k, v in before.items() if k != CO
    }


def test_charger_removal_is_applied(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()
    _load(pipeline_conn, raw)
    station(raw, CO)["punto_electrico"] = []

    _load(pipeline_conn, raw)

    assert CO not in _charger_ids(pipeline_conn)


def test_null_logo_does_not_erase_existing_logo(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()[:1]
    brand = raw[0]["distribuidor"]["marca"].strip()
    raw[0]["distribuidor"]["logo"] = "https://cdn.example.test/logo.jpg"
    _load(pipeline_conn, raw)

    raw[0]["distribuidor"]["logo"] = "https://api.example.test/"
    _load(pipeline_conn, raw)

    stored = _scalar(pipeline_conn, "SELECT logo_url FROM combus.brand WHERE name = %s", brand)
    assert stored == "https://cdn.example.test/logo.jpg"


def test_station_change_bumps_updated_at(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()
    _load(pipeline_conn, raw)
    before = _updated_at(pipeline_conn, PE)
    station(raw, PE)["ubicacion"]["direccion"] = "Nueva dirección 123"

    _load(pipeline_conn, raw)

    assert _updated_at(pipeline_conn, PE) > before


def test_failed_load_rolls_back_everything(pipeline_conn: psycopg.Connection) -> None:
    data = _normalized(sample_raw())
    data.stations.append(
        StationRow("zz999", data.stations[0].brand_name, "99999", "dir", None, None, False, None)
    )

    with pytest.raises(psycopg.errors.ForeignKeyViolation), pipeline_conn.transaction():
        load(pipeline_conn, data)

    assert _n(pipeline_conn, "station") == 0
    assert _n(pipeline_conn, "region") == 0


def test_price_with_unknown_fuel_is_not_loaded(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()
    station(raw, PE)["precios"] = {"93": price(), "XYZ": price()}

    _load(pipeline_conn, raw)

    assert _prices_of(pipeline_conn, PE) == 1


# ── Historial de precios ─────────────────────────────────────────────────────


def _history(conn: psycopg.Connection, code: str, fuel: str, mode: str) -> list[tuple[Any, Any]]:
    rows = conn.execute(
        "SELECT source_updated_at, price FROM combus.station_price_history"
        " WHERE station_code = %s AND fuel_code = %s AND service_mode = %s"
        " ORDER BY source_updated_at",
        (code, fuel, mode),
    )
    return [(r[0], float(r[1])) for r in rows]


def test_first_load_seeds_history_with_current_prices(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()

    counters = _load(pipeline_conn, raw)

    expected = sum(len(s.get("precios", {})) for s in raw)
    assert counters.history_rows == expected
    assert _n(pipeline_conn, "station_price_history") == expected


def test_price_change_appends_a_history_row_and_keeps_the_old_one(
    pipeline_conn: psycopg.Connection,
) -> None:
    raw = sample_raw()
    _load(pipeline_conn, raw)
    p = station(raw, PE)["precios"]["93"]
    old_price = float(p["precio"])
    p["precio"] = "1999.000"
    p["fecha_actualizacion"] = "2027-01-15"

    counters = _load(pipeline_conn, raw)

    assert counters.history_rows == 1
    history = _history(pipeline_conn, PE, "93", "assisted")
    assert [price for _, price in history][-2:] == [old_price, 1999.0]


def test_new_source_timestamp_with_same_price_is_recorded(
    pipeline_conn: psycopg.Connection,
) -> None:
    raw = sample_raw()
    _load(pipeline_conn, raw)
    station(raw, PE)["precios"]["93"]["fecha_actualizacion"] = "2027-02-01"

    counters = _load(pipeline_conn, raw)

    assert counters.history_rows == 1
    assert len(_history(pipeline_conn, PE, "93", "assisted")) == 2


def test_price_corrected_in_place_updates_the_history_row_of_that_timestamp(
    pipeline_conn: psycopg.Connection,
) -> None:
    raw = sample_raw()
    _load(pipeline_conn, raw)
    before = _history(pipeline_conn, PE, "93", "assisted")
    station(raw, PE)["precios"]["93"]["precio"] = "1777.000"

    counters = _load(pipeline_conn, raw)

    after = _history(pipeline_conn, PE, "93", "assisted")
    assert counters.history_rows == 1
    assert len(after) == len(before)
    assert after[-1][1] == 1777.0


def test_history_survives_series_removal_and_reappearance_without_duplicates(
    pipeline_conn: psycopg.Connection,
) -> None:
    raw = sample_raw()
    _load(pipeline_conn, raw)
    removed = station(raw, PE)["precios"].pop("A93")
    expected = _history(pipeline_conn, PE, "93", "self_service")

    _load(pipeline_conn, raw)
    assert _history(pipeline_conn, PE, "93", "self_service") == expected

    station(raw, PE)["precios"]["A93"] = removed
    counters = _load(pipeline_conn, raw)

    assert counters.history_rows == 0
    assert _history(pipeline_conn, PE, "93", "self_service") == expected


def test_stations_with_history_cannot_be_deleted(pipeline_conn: psycopg.Connection) -> None:
    _load(pipeline_conn, sample_raw())

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        pipeline_conn.execute("DELETE FROM combus.station WHERE code = %s", (PE,))


def test_series_without_history_are_seeded(pipeline_conn: psycopg.Connection) -> None:
    raw = sample_raw()
    _load(pipeline_conn, raw)
    pipeline_conn.execute("DELETE FROM combus.station_price_history")

    counters = _load(pipeline_conn, raw)

    assert counters.history_rows == _n(pipeline_conn, "station_price")
