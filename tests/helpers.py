import copy
import json
from pathlib import Path
from typing import Any

FIXTURE = Path(__file__).parent / "fixtures" / "stations_sample.json"

FUELS = {
    "93": "$/L",
    "95": "$/L",
    "97": "$/L",
    "DI": "$/L",
    "KE": "$/L",
    "GLP": "$/m3",
    "GNC": "$/m3",
}


def sample_raw() -> list[dict[str, Any]]:
    """Copia nueva de la muestra redactada (6 estaciones representativas)."""
    return copy.deepcopy(json.loads(FIXTURE.read_text(encoding="utf-8")))


def station(raw: list[dict[str, Any]], code: str) -> dict[str, Any]:
    return next(s for s in raw if s["codigo"].strip() == code)


def price(**overrides: str) -> dict[str, str]:
    base = {
        "unidad_cobro": "$/L",
        "precio": "1500.000",
        "fecha_actualizacion": "2026-12-03",
        "hora_actualizacion": "10:20:52",
        "tipo_atencion": "Asistido",
    }
    return {**base, **overrides}
