import json
from datetime import date, time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from combus.cne.models import CnePayloadError, parse_stations

FIXTURE = Path(__file__).parent / "fixtures" / "stations_sample.json"


@pytest.fixture
def raw() -> list[dict[str, Any]]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_sample_validates_without_errors(raw: list[dict[str, Any]]) -> None:
    result = parse_stations(raw)

    assert result.errors == []
    assert [s.codigo for s in result.stations] == [r["codigo"] for r in raw]


def test_fields_are_parsed_to_native_types(raw: list[dict[str, Any]]) -> None:
    stations = {s.codigo.strip(): s for s in parse_stations(raw).stations}

    station = stations["pe1510101"]
    assert station.precios["A93"].tipo_atencion == "Autoservicio"
    price = station.precios["93"]
    assert isinstance(price.precio, Decimal)
    assert isinstance(price.fecha_actualizacion, date)
    assert isinstance(price.hora_actualizacion, time)
    assert isinstance(station.ubicacion.latitud, Decimal)
    assert station.en_mantenimiento is False


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        ("-32,873774", Decimal("-32.873774")),
        (" -71,2423", Decimal("-71.2423")),
        ("-33.4489\r\n", Decimal("-33.4489")),
        ("-70.5  ", Decimal("-70.5")),
    ],
)
def test_coordinates_with_source_quirks_are_cleaned(
    raw: list[dict[str, Any]], raw_value: str, expected: Decimal
) -> None:
    raw[0]["ubicacion"]["latitud"] = raw_value

    result = parse_stations(raw)

    assert result.errors == []
    assert result.stations[0].ubicacion.latitud == expected


def test_non_numeric_coordinate_is_still_rejected(raw: list[dict[str, Any]]) -> None:
    raw[0]["ubicacion"]["longitud"] = "n/a"

    assert [e.index for e in parse_stations(raw).errors] == [0]


def test_edge_cases_in_sample(raw: list[dict[str, Any]]) -> None:
    stations = parse_stations(raw).stations

    assert any(s.precios == {} for s in stations)  # estación sin la clave `precios`
    assert any(s.en_mantenimiento for s in stations)
    assert any(s.horario_atencion for s in stations)
    assert any(len(s.punto_electrico) >= 3 for s in stations)


def test_unknown_fields_are_ignored(raw: list[dict[str, Any]]) -> None:
    raw[0]["campo_nuevo"] = {"x": 1}
    raw[0]["ubicacion"]["otro"] = "y"

    assert parse_stations(raw).errors == []


def test_invalid_row_is_reported_and_the_rest_kept(raw: list[dict[str, Any]]) -> None:
    code = raw[1]["codigo"]
    raw[1]["precios"]["93"]["precio"] = "SECRETO-NO-NUMERICO"
    del raw[2]["ubicacion"]

    result = parse_stations(raw)

    assert len(result.stations) == len(raw) - 2
    assert [(e.index, e.station_code) for e in result.errors] == [(1, code), (2, raw[2]["codigo"])]
    assert "precios.93.precio" in result.errors[0].detail
    assert "ubicacion" in result.errors[1].detail
    assert all("SECRETO" not in e.detail for e in result.errors)


def test_row_without_code_is_reported(raw: list[dict[str, Any]]) -> None:
    result = parse_stations([{"foo": "bar"}, *raw])

    assert result.errors[0].station_code is None
    assert len(result.stations) == len(raw)


@pytest.mark.parametrize("payload", [{"data": []}, "texto", None, 3])
def test_non_list_payload_is_rejected(payload: object) -> None:
    with pytest.raises(CnePayloadError):
        parse_stations(payload)
