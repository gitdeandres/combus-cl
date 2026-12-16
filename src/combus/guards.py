"""Guardas de sanidad (diseño §8).

Evitan que una respuesta parcial o corrupta del CNE desactive o reemplace datos buenos.
Se evalúan antes de escribir cualquier dato.
"""

# Se aborta si las estaciones válidas caen más de este porcentaje frente a la última corrida
# exitosa, o si más de este porcentaje de las filas es inválido.
MAX_VOLUME_DROP_PERCENT = 20
MAX_INVALID_PERCENT = 2


class GuardError(Exception):
    """La corrida se aborta sin modificar datos."""


def check(
    *,
    total_rows: int,
    valid_stations: int,
    invalid_rows: int,
    previous_stations: int | None,
) -> None:
    """Lanza ``GuardError`` si el payload no es confiable.

    ``previous_stations`` es ``stations_seen`` de la última corrida exitosa (``None`` si es la
    primera: no hay con qué comparar).
    """
    if total_rows == 0:
        raise GuardError("El payload no trae estaciones")

    if invalid_rows * 100 > total_rows * MAX_INVALID_PERCENT:
        raise GuardError(
            f"{invalid_rows} de {total_rows} filas son inválidas "
            f"(más del {MAX_INVALID_PERCENT} % permitido)"
        )

    if previous_stations is not None:
        minimum = previous_stations * (100 - MAX_VOLUME_DROP_PERCENT)
        if valid_stations * 100 < minimum:
            raise GuardError(
                f"Llegaron {valid_stations} estaciones válidas y la última corrida exitosa "
                f"tuvo {previous_stations} (caída de más del {MAX_VOLUME_DROP_PERCENT} %)"
            )
