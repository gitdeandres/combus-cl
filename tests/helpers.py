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


def bulk_raw(count: int = 100) -> list[dict[str, Any]]:
    """Payload de ``count`` estaciones: la muestra más copias con códigos únicos.

    Las guardas de sanidad miden porcentajes, así que los tests de filas inválidas o de caída
    de volumen necesitan un payload lo bastante grande.
    """
    raw = sample_raw()
    template = raw[0]
    for i in range(len(raw), count):
        clone = copy.deepcopy(template)
        clone["codigo"] = f"bulk{i:04d}"
        raw.append(clone)
    return raw[:count]
