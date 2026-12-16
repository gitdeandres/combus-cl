from datetime import timedelta
from decimal import Decimal
from typing import Any

from combus.cne.models import parse_stations
from combus.normalize import NormalizedData, normalize
from tests.helpers import FUELS, price, sample_raw, station


def _run(raw: list[dict[str, Any]]) -> NormalizedData:
    parsed = parse_stations(raw)
    assert parsed.errors == []
    return normalize(parsed.stations, FUELS)


def _details(data: NormalizedData, severity: str) -> list[str]:
    return [i.detail for i in data.issues if i.severity == severity]


def test_sample_normalizes_without_errors() -> None:
    raw = sample_raw()
    data = _run(raw)

    assert [i for i in data.issues if i.severity == "error"] == []
    assert len(data.stations) == len(raw)
    assert len(data.prices) == sum(len(s.get("precios", {})) for s in raw)
    assert len(data.chargers) == sum(len(s["punto_electrico"]) for s in raw)
    assert data.rejected_codes == set()


def test_self_service_prefix_is_split_from_fuel_code() -> None:
    data = _run(sample_raw())

    rows = {
        (p.raw_fuel_code, p.fuel_code, p.service_mode)
        for p in data.prices
        if p.station_code == "pe1510101"
    }
    assert ("A93", "93", "self_service") in rows
    assert ("93", "93", "assisted") in rows


def test_station_code_is_trimmed() -> None:
    raw = sample_raw()
    raw[0]["codigo"] = f"  {raw[0]['codigo']} "

    data = _run(raw)

    assert data.stations[0].code == raw[0]["codigo"].strip()
    assert all(
        p.station_code == data.stations[0].code
        for p in data.prices
        if p.station_code == data.stations[0].code
    )


def test_price_timestamp_uses_santiago_time() -> None:
    raw = sample_raw()
    station(raw, "pe1510101")["precios"] = {
        "93": price(fecha_actualizacion="2026-12-03", hora_actualizacion="10:20:52"),
        "95": price(fecha_actualizacion="2026-07-01", hora_actualizacion="08:00:00"),
    }

    data = _run(raw)

    stamps = {
        p.fuel_code: p.source_updated_at for p in data.prices if p.station_code == "pe1510101"
    }
    assert stamps["93"].utcoffset() == timedelta(hours=-3)  # verano
    assert stamps["95"].utcoffset() == timedelta(hours=-4)  # invierno
    assert stamps["93"].isoformat() == "2026-12-03T10:20:52-03:00"


def test_price_and_coordinates_are_quantized() -> None:
    raw = sample_raw()
    st = station(raw, "pe1510101")
    st["precios"] = {"93": price(precio="1630.0005")}
    st["ubicacion"]["latitud"] = "-18.481725571714396"

    data = _run(raw)

    assert next(p for p in data.prices if p.station_code == "pe1510101").price == Decimal(
        "1630.001"
    )
    assert next(s for s in data.stations if s.code == "pe1510101").latitude == Decimal(
        "-18.4817256"
    )


def test_generic_logo_becomes_null() -> None:
    raw = sample_raw()[:1]
    raw[0]["distribuidor"]["logo"] = "https://api.example.test/"

    assert _run(raw).brands[raw[0]["distribuidor"]["marca"].strip()] is None


def test_brand_keeps_first_real_logo() -> None:
    raw = sample_raw()
    for s in raw:
        s["distribuidor"]["marca"] = "MARCA"
    raw[0]["distribuidor"]["logo"] = "https://api.example.test/"
    raw[1]["distribuidor"]["logo"] = "https://cdn.example.test/logo.jpg"

    assert _run(raw).brands["MARCA"] == "https://cdn.example.test/logo.jpg"


def test_only_enabled_services_are_kept() -> None:
    raw = sample_raw()
    raw[0]["servicios"] = {"Baño público": True, "Farmacia": False, " Duchas ": True}

    data = _run(raw)

    code = raw[0]["codigo"].strip()
    assert {s for c, s in data.station_services if c == code} == {"Baño público", "Duchas"}
    assert "Farmacia" not in data.services


def test_unknown_fuel_skips_only_that_price() -> None:
    raw = sample_raw()
    station(raw, "pe1510101")["precios"] = {"93": price(), "XYZ": price()}

    data = _run(raw)

    assert [p.fuel_code for p in data.prices if p.station_code == "pe1510101"] == ["93"]
    assert any("combustible desconocido" in d for d in _details(data, "error"))
    assert "pe1510101" in {s.code for s in data.stations}


def test_unknown_service_mode_skips_price() -> None:
    raw = sample_raw()
    station(raw, "pe1510101")["precios"] = {"93": price(tipo_atencion="Otro")}

    data = _run(raw)

    assert [p for p in data.prices if p.station_code == "pe1510101"] == []
    assert any("tipo de atención" in d for d in _details(data, "error"))


def test_prefix_mismatch_warns_and_service_mode_wins() -> None:
    raw = sample_raw()
    station(raw, "pe1510101")["precios"] = {"A93": price(tipo_atencion="Asistido")}

    data = _run(raw)

    row = next(p for p in data.prices if p.station_code == "pe1510101")
    assert (row.fuel_code, row.service_mode, row.raw_fuel_code) == ("93", "assisted", "A93")
    assert any("prefijo" in d for d in _details(data, "warning"))


def test_unit_mismatch_skips_price() -> None:
    raw = sample_raw()
    station(raw, "pe1510101")["precios"] = {"93": price(unidad_cobro="$/m3")}

    data = _run(raw)

    assert [p for p in data.prices if p.station_code == "pe1510101"] == []
    assert any("unidad" in d for d in _details(data, "error"))


def test_non_positive_or_overflowing_price_is_skipped() -> None:
    raw = sample_raw()
    station(raw, "pe1510101")["precios"] = {
        "93": price(precio="0"),
        "95": price(precio="-5"),
        "97": price(precio="99999999"),
        "DI": price(precio="1200"),
    }

    data = _run(raw)

    assert [p.fuel_code for p in data.prices if p.station_code == "pe1510101"] == ["DI"]
    assert len(_details(data, "error")) == 3


def test_duplicate_price_slot_keeps_most_recent() -> None:
    raw = sample_raw()
    station(raw, "pe1510101")["precios"] = {
        "93": price(precio="1000", fecha_actualizacion="2026-01-01"),
        "A93": price(precio="2000", fecha_actualizacion="2026-06-01", tipo_atencion="Asistido"),
    }

    data = _run(raw)

    rows = [p for p in data.prices if p.station_code == "pe1510101"]
    assert [(p.price, p.raw_fuel_code) for p in rows] == [(Decimal("2000.000"), "A93")]
    assert any("duplica" in d for d in _details(data, "warning"))


def test_coordinates_outside_chile_are_nulled_but_station_kept() -> None:
    raw = sample_raw()
    st = station(raw, "pe1510101")
    st["ubicacion"]["latitud"] = "40.4"
    st["ubicacion"]["longitud"] = "-3.7"

    data = _run(raw)

    row = next(s for s in data.stations if s.code == "pe1510101")
    assert (row.latitude, row.longitude) == (None, None)
    assert any("coordenadas" in d for d in _details(data, "warning"))


def test_station_with_invalid_region_is_rejected() -> None:
    raw = sample_raw()
    raw[1]["ubicacion"]["codigo_region"] = "123"

    data = _run(raw)

    code = raw[1]["codigo"].strip()
    assert code in data.rejected_codes
    assert code not in {s.code for s in data.stations}
    assert all(p.station_code != code for p in data.prices)


def test_duplicate_station_code_rejects_the_second_one() -> None:
    raw = sample_raw()
    raw.append({**raw[0], "codigo": f"{raw[0]['codigo']} "})

    data = _run(raw)

    assert len(data.stations) == len(raw) - 1
    assert any("duplicado" in d for d in _details(data, "error"))


def test_empty_address_or_brand_is_rejected() -> None:
    raw = sample_raw()
    raw[0]["ubicacion"]["direccion"] = "  "
    raw[1]["distribuidor"]["marca"] = ""

    data = _run(raw)

    assert len(data.stations) == len(raw) - 2
    assert len(data.rejected_codes) == 2


def test_charger_normalization() -> None:
    raw = sample_raw()
    st = station(raw, "co210112")
    st["punto_electrico"] = [
        {
            "tiene_cable": "SI",
            "conexion": "AC",
            "tipo_conexion": "CCS2 ",
            "potencia_unitaria_kw": 22,
            "cantidad_conectores": 1,
        },
        {
            "tiene_cable": "no",
            "conexion": "DC",
            "tipo_conexion": "CHADEMO",
            "potencia_unitaria_kw": 50,
            "cantidad_conectores": 2,
        },
        {
            "tiene_cable": "?",
            "conexion": "DC",
            "tipo_conexion": "GB/T",
            "potencia_unitaria_kw": 60,
            "cantidad_conectores": 1,
        },
        {
            "tiene_cable": "SI",
            "conexion": "AC",
            "tipo_conexion": "X",
            "potencia_unitaria_kw": -1,
            "cantidad_conectores": 1,
        },
    ]

    data = _run(raw)

    chargers = [c for c in data.chargers if c.station_code == "co210112"]
    assert [(c.has_cable, c.connector_type) for c in chargers] == [
        (True, "CCS2"),
        (False, "CHADEMO"),
        (None, "GB/T"),
    ]
    assert any("punto de carga" in d for d in _details(data, "error"))


def test_conflicting_region_name_warns_and_keeps_first() -> None:
    raw = sample_raw()
    first = raw[0]["ubicacion"]
    raw[1]["ubicacion"]["codigo_region"] = first["codigo_region"]
    raw[1]["ubicacion"]["nombre_region"] = "Otro nombre"

    data = _run(raw)

    assert data.regions[first["codigo_region"]] == first["nombre_region"].strip()
    assert any("región" in d for d in _details(data, "warning"))


def test_maintenance_and_opening_hours() -> None:
    data = _run(sample_raw())

    assert any(s.in_maintenance for s in data.stations)
    assert any(s.opening_hours for s in data.stations)
