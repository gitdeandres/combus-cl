"""Normalización del contrato del CNE a las filas que se cargan en la base (diseño §6).

Funciones puras, sin acceso a la base. Lo que no se puede normalizar se descarta y queda
registrado como ``Issue``: ``error`` si se omite la estación o el dato, ``warning`` si se
conserva con una corrección o una advertencia.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal
from zoneinfo import ZoneInfo

from combus.cne.models import Charger, Price, Station

SANTIAGO = ZoneInfo("America/Santiago")

_LAT_RANGE = (Decimal(-56), Decimal(-17))
_LON_RANGE = (Decimal(-110), Decimal(-66))
_MODES = {"asistido": "assisted", "autoservicio": "self_service"}
_SELF_SERVICE_PREFIX = "A"

Severity = Literal["error", "warning"]


@dataclass(frozen=True)
class Issue:
    station_code: str | None
    detail: str
    severity: Severity = "error"


@dataclass(frozen=True)
class StationRow:
    code: str
    brand_name: str
    commune_code: str
    address: str
    latitude: Decimal | None
    longitude: Decimal | None
    in_maintenance: bool
    opening_hours: str | None


@dataclass(frozen=True)
class ChargerRow:
    station_code: str
    has_cable: bool | None
    current_type: str
    connector_type: str
    power_kw: Decimal
    connector_count: int


@dataclass(frozen=True)
class PriceRow:
    station_code: str
    fuel_code: str
    service_mode: str
    price: Decimal
    source_updated_at: datetime
    raw_fuel_code: str


@dataclass
class NormalizedData:
    regions: dict[str, str] = field(default_factory=dict[str, str])
    communes: dict[str, tuple[str, str]] = field(default_factory=dict[str, tuple[str, str]])
    brands: dict[str, str | None] = field(default_factory=dict[str, str | None])
    services: set[str] = field(default_factory=set[str])
    stations: list[StationRow] = field(default_factory=list[StationRow])
    station_services: set[tuple[str, str]] = field(default_factory=set[tuple[str, str]])
    chargers: list[ChargerRow] = field(default_factory=list[ChargerRow])
    prices: list[PriceRow] = field(default_factory=list[PriceRow])
    issues: list[Issue] = field(default_factory=list[Issue])
    # Estaciones omitidas por completo (no se deben desactivar por no estar cargadas).
    rejected_codes: set[str] = field(default_factory=set[str])
    # Filas omitidas por completo (incluye las sin código, que no entran en `rejected_codes`).
    rejected_rows: int = 0

    def error(self, station_code: str | None, detail: str) -> None:
        self.issues.append(Issue(station_code, detail, "error"))

    def warn(self, station_code: str | None, detail: str) -> None:
        self.issues.append(Issue(station_code, detail, "warning"))


def normalize(stations: Sequence[Station], fuels: Mapping[str, str]) -> NormalizedData:
    """``fuels`` es el catálogo ``fuel_type``: código → unidad de cobro."""
    out = NormalizedData()
    seen: set[str] = set()
    for st in stations:
        code = st.codigo.strip()
        reason = _station_problem(st, code, seen)
        if reason:
            out.error(code or None, reason)
            out.rejected_rows += 1
            if code:
                out.rejected_codes.add(code)
            continue
        seen.add(code)
        _add_station(out, st, code, fuels)
    return out


def _station_problem(st: Station, code: str, seen: set[str]) -> str | None:
    loc = st.ubicacion
    if not code:
        return "código de estación vacío"
    if code in seen:
        return "código de estación duplicado en el payload"
    if len(loc.codigo_region.strip()) != 2 or not loc.nombre_region.strip():
        return "región inválida"
    if len(loc.codigo_comuna.strip()) != 5 or not loc.nombre_comuna.strip():
        return "comuna inválida"
    if not loc.direccion.strip():
        return "dirección vacía"
    if not st.distribuidor.marca.strip():
        return "marca vacía"
    return None


def _add_station(out: NormalizedData, st: Station, code: str, fuels: Mapping[str, str]) -> None:
    loc = st.ubicacion
    region_code, commune_code = loc.codigo_region.strip(), loc.codigo_comuna.strip()
    brand = st.distribuidor.marca.strip()

    _merge_region(out, region_code, loc.nombre_region.strip(), code)
    _merge_commune(out, commune_code, region_code, loc.nombre_comuna.strip(), code)
    _merge_brand(out, brand, _clean_logo(st.distribuidor.logo), code)

    lat, lon = _coordinates(loc.latitud, loc.longitud)
    if lat is None and lon is None:
        out.warn(code, "coordenadas fuera de rango; se guardan sin ubicación")
    out.stations.append(
        StationRow(
            code=code,
            brand_name=brand,
            commune_code=commune_code,
            address=loc.direccion.strip(),
            latitude=lat,
            longitude=lon,
            in_maintenance=st.en_mantenimiento,
            opening_hours=(st.horario_atencion or "").strip() or None,
        )
    )

    for name, enabled in st.servicios.items():
        if enabled and name.strip():
            out.services.add(name.strip())
            out.station_services.add((code, name.strip()))

    for charger in st.punto_electrico:
        row = _charger(code, charger, out)
        if row:
            out.chargers.append(row)

    _add_prices(out, code, st.precios, fuels)


def _merge_region(out: NormalizedData, code: str, name: str, station: str) -> None:
    current = out.regions.setdefault(code, name)
    if current != name:
        out.warn(station, f"región {code} con nombres distintos; se usa «{current}»")


def _merge_commune(out: NormalizedData, code: str, region: str, name: str, station: str) -> None:
    current = out.communes.setdefault(code, (region, name))
    if current != (region, name):
        out.warn(station, f"comuna {code} con datos distintos; se usa «{current[1]}»")


def _merge_brand(out: NormalizedData, name: str, logo: str | None, station: str) -> None:
    if name not in out.brands or out.brands[name] is None:
        out.brands[name] = logo
    elif logo is not None and logo != out.brands[name]:
        out.warn(station, f"marca «{name}» con logos distintos; se usa el primero")


def _clean_logo(logo: str) -> str | None:
    logo = logo.strip()
    return None if not logo or logo.endswith("/") else logo


def _quantize(value: Decimal, exp: Decimal, limit: Decimal) -> Decimal | None:
    try:
        rounded = value.quantize(exp, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None
    return rounded if abs(rounded) < limit else None


def _coordinates(lat: Decimal, lon: Decimal) -> tuple[Decimal | None, Decimal | None]:
    if not (_LAT_RANGE[0] <= lat <= _LAT_RANGE[1] and _LON_RANGE[0] <= lon <= _LON_RANGE[1]):
        return None, None
    exp, limit = Decimal("0.0000001"), Decimal(1000)
    return _quantize(lat, exp, limit), _quantize(lon, exp, limit)


def _charger(code: str, charger: Charger, out: NormalizedData) -> ChargerRow | None:
    power = _quantize(charger.potencia_unitaria_kw, Decimal("0.1"), Decimal(100_000))
    count = charger.cantidad_conectores
    if power is None or power < 0 or not 0 <= count <= 32767:
        out.error(code, "punto de carga con potencia o cantidad inválida; se omite")
        return None
    cable = charger.tiene_cable.strip().upper()
    return ChargerRow(
        station_code=code,
        has_cable={"SI": True, "NO": False}.get(cable),
        current_type=charger.conexion,
        connector_type=charger.tipo_conexion.strip(),
        power_kw=power,
        connector_count=count,
    )


def _add_prices(
    out: NormalizedData, code: str, prices: Mapping[str, Price], fuels: Mapping[str, str]
) -> None:
    chosen: dict[tuple[str, str], PriceRow] = {}
    for key, price in sorted(prices.items()):
        row = _price(out, code, key.strip(), price, fuels)
        if row is None:
            continue
        slot = (row.fuel_code, row.service_mode)
        previous = chosen.get(slot)
        if previous is None or row.source_updated_at > previous.source_updated_at:
            chosen[slot] = row
            dropped = previous.raw_fuel_code if previous else None
        else:
            dropped = row.raw_fuel_code
        if dropped:
            out.warn(
                code,
                f"precio «{dropped}» duplica {slot[0]}/{slot[1]}; se conserva el más reciente",
            )
    out.prices.extend(chosen.values())


def _price(
    out: NormalizedData, code: str, key: str, price: Price, fuels: Mapping[str, str]
) -> PriceRow | None:
    mode = _MODES.get(price.tipo_atencion.strip().lower())
    if mode is None:
        out.error(code, f"precio «{key}»: tipo de atención desconocido; se omite")
        return None

    has_prefix = key.startswith(_SELF_SERVICE_PREFIX) and key[1:] in fuels
    fuel = key[1:] if has_prefix else key
    if fuel not in fuels:
        out.error(code, f"precio «{key}»: combustible desconocido; se omite")
        return None
    if has_prefix != (mode == "self_service"):
        out.warn(
            code,
            f"precio «{key}»: el prefijo no coincide con tipo_atencion; manda tipo_atencion",
        )

    if price.unidad_cobro.strip() != fuels[fuel]:
        out.error(code, f"precio «{key}»: unidad distinta a la del catálogo; se omite")
        return None
    amount = _quantize(price.precio, Decimal("0.001"), Decimal(10_000_000))
    if amount is None or amount <= 0:
        out.error(code, f"precio «{key}»: valor inválido; se omite")
        return None

    return PriceRow(
        station_code=code,
        fuel_code=fuel,
        service_mode=mode,
        price=amount,
        source_updated_at=datetime.combine(
            price.fecha_actualizacion, price.hora_actualizacion, tzinfo=SANTIAGO
        ),
        raw_fuel_code=key,
    )
