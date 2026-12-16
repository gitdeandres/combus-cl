import pytest

from combus.guards import GuardError, check


def _check(
    total: int = 1000, valid: int = 1000, invalid: int = 0, previous: int | None = 1000
) -> None:
    check(total_rows=total, valid_stations=valid, invalid_rows=invalid, previous_stations=previous)


def test_healthy_payload_passes() -> None:
    _check()


def test_empty_payload_is_rejected() -> None:
    with pytest.raises(GuardError, match="no trae estaciones"):
        _check(total=0, valid=0, previous=None)


@pytest.mark.parametrize(("invalid", "passes"), [(0, True), (20, True), (21, False), (500, False)])
def test_invalid_rows_above_two_percent_are_rejected(invalid: int, passes: bool) -> None:
    if passes:
        _check(invalid=invalid, valid=1000 - invalid, previous=None)
    else:
        with pytest.raises(GuardError, match="inválidas"):
            _check(invalid=invalid, valid=1000 - invalid, previous=None)


@pytest.mark.parametrize(
    ("valid", "passes"),
    [(1200, True), (1000, True), (801, True), (800, True), (799, False), (0, False)],
)
def test_volume_drop_above_twenty_percent_is_rejected(valid: int, passes: bool) -> None:
    if passes:
        _check(valid=valid, total=valid)
    else:
        with pytest.raises(GuardError, match="caída"):
            _check(valid=valid, total=max(valid, 1))


def test_first_run_has_no_volume_baseline() -> None:
    _check(valid=3, total=3, previous=None)


def test_previous_run_with_few_stations_is_compared_proportionally() -> None:
    _check(valid=4, total=4, previous=5)  # 80 %: en el límite
    with pytest.raises(GuardError):
        _check(valid=3, total=3, previous=5)
