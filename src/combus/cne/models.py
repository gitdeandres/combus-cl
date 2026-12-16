"""Modelos del contrato de la API del CNE.

Validan la *forma* del payload (campos requeridos y tipos) y descartan campos
desconocidos. Las reglas semánticas (rangos, combustibles conocidos, mapeo de
modalidades) pertenecen a la normalización.
"""

from dataclasses import dataclass
from datetime import date, time
from decimal import Decimal
from typing import cast

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator


class CnePayloadError(Exception):
    """La respuesta del CNE no tiene la forma esperada."""


class _Contract(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class LoginResponse(_Contract):
    token: SecretStr


class Brand(_Contract):
    marca: str
    logo: str


class Location(_Contract):
    nombre_region: str
    codigo_region: str
    nombre_comuna: str
    codigo_comuna: str
    direccion: str
    latitud: Decimal
    longitud: Decimal

    @field_validator("latitud", "longitud", mode="before")
    @classmethod
    def _clean_coordinate(cls, value: object) -> object:
        # El origen trae espacios, saltos de línea y a veces coma como separador decimal.
        if isinstance(value, str):
            return value.strip().replace(",", ".")
        return value


class Charger(_Contract):
    tiene_cable: str
    conexion: str
    tipo_conexion: str
    potencia_unitaria_kw: Decimal
    cantidad_conectores: int


class Price(_Contract):
    unidad_cobro: str
    precio: Decimal
    fecha_actualizacion: date
    hora_actualizacion: time
    tipo_atencion: str


class Station(_Contract):
    codigo: str
    en_mantenimiento: bool
    horario_atencion: str | None
    distribuidor: Brand
    servicios: dict[str, bool]
    ubicacion: Location
    punto_electrico: list[Charger] = Field(default_factory=list[Charger])
    precios: dict[str, Price] = Field(default_factory=dict[str, Price])


@dataclass(frozen=True)
class RowError:
    index: int
    station_code: str | None
    detail: str


@dataclass(frozen=True)
class ParsedStations:
    stations: list[Station]
    errors: list[RowError]


def parse_stations(payload: object) -> ParsedStations:
    """Valida cada estación por separado: las inválidas se reportan y no detienen el resto.

    Lanza ``CnePayloadError`` si el payload no es una lista.
    """
    if not isinstance(payload, list):
        raise CnePayloadError(
            f"Se esperaba una lista de estaciones y llegó {type(payload).__name__}"
        )

    stations: list[Station] = []
    errors: list[RowError] = []
    for index, item in enumerate(cast(list[object], payload)):
        try:
            stations.append(Station.model_validate(item))
        except ValidationError as exc:
            errors.append(RowError(index, _station_code(item), _summarize(exc)))
    return ParsedStations(stations, errors)


def _station_code(item: object) -> str | None:
    if isinstance(item, dict):
        code = cast(dict[str, object], item).get("codigo")
        if isinstance(code, str):
            return code
    return None


def _summarize(exc: ValidationError) -> str:
    # Sin el valor de entrada: el detalle se persiste y no debe arrastrar datos del origen.
    problems = exc.errors(include_input=False, include_url=False, include_context=False)
    return "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in problems)
