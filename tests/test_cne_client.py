import hashlib
import json
from datetime import UTC, datetime

import httpx
import pytest
import respx
from tenacity import wait_none

from combus.cne.client import (
    MAX_RETRY_AFTER,
    USER_AGENT,
    CneAuthError,
    CneClient,
    CneHttpError,
    parse_retry_after,
)
from combus.cne.models import CnePayloadError
from combus.config import CneSettings

BASE = "https://cne.test"
PASSWORD = "super-secret-password"
STATIONS = [{"codigo": "x1"}]


@pytest.fixture
def settings() -> CneSettings:
    return CneSettings(
        cne_base_url=BASE,
        cne_login_path="/login",
        cne_stations_path="/stations",
        cne_email="user@example.test",
        cne_password=PASSWORD,  # pyright: ignore[reportArgumentType]
    )


@pytest.fixture
def client(settings: CneSettings) -> CneClient:
    return CneClient(settings, wait=wait_none(), max_attempts=5)


def _login_ok(token: str = "tok-1") -> httpx.Response:
    return httpx.Response(200, json={"token": token})


def test_login_and_download(client: CneClient, respx_mock: respx.MockRouter) -> None:
    body = json.dumps(STATIONS).encode()
    login = respx_mock.post(f"{BASE}/login").mock(return_value=_login_ok())
    stations = respx_mock.get(f"{BASE}/stations").mock(
        return_value=httpx.Response(200, content=body)
    )

    result = client.fetch_stations()

    assert result.data == STATIONS
    assert result.sha256 == hashlib.sha256(body).hexdigest()
    sent = login.calls.last.request
    assert sent.headers["content-type"] == "application/x-www-form-urlencoded"
    assert b"email=user%40example.test" in sent.content
    assert stations.calls.last.request.headers["authorization"] == "Bearer tok-1"


def test_expired_token_triggers_one_relogin(
    client: CneClient, respx_mock: respx.MockRouter
) -> None:
    login = respx_mock.post(f"{BASE}/login").mock(side_effect=[_login_ok("old"), _login_ok("new")])
    stations = respx_mock.get(f"{BASE}/stations").mock(
        side_effect=[httpx.Response(401), httpx.Response(200, json=STATIONS)]
    )

    result = client.fetch_stations()

    assert result.data == STATIONS
    assert login.call_count == 2
    assert stations.calls.last.request.headers["authorization"] == "Bearer new"


def test_persistent_401_raises_auth_error_after_one_relogin(
    client: CneClient, respx_mock: respx.MockRouter
) -> None:
    login = respx_mock.post(f"{BASE}/login").mock(return_value=_login_ok())
    respx_mock.get(f"{BASE}/stations").mock(return_value=httpx.Response(401))

    with pytest.raises(CneAuthError):
        client.fetch_stations()

    assert login.call_count == 2


@pytest.mark.parametrize("status", [401, 403, 422])
def test_rejected_credentials_are_not_retried(
    client: CneClient, respx_mock: respx.MockRouter, status: int
) -> None:
    login = respx_mock.post(f"{BASE}/login").mock(return_value=httpx.Response(status))

    with pytest.raises(CneAuthError) as info:
        client.fetch_stations()

    assert login.call_count == 1
    assert PASSWORD not in str(info.value)


@pytest.mark.parametrize("status", [500, 503, 429])
def test_transient_status_is_retried_until_success(
    client: CneClient, respx_mock: respx.MockRouter, status: int
) -> None:
    respx_mock.post(f"{BASE}/login").mock(return_value=_login_ok())
    stations = respx_mock.get(f"{BASE}/stations").mock(
        side_effect=[
            httpx.Response(status),
            httpx.Response(status),
            httpx.Response(200, json=STATIONS),
        ]
    )

    assert client.fetch_stations().data == STATIONS
    assert stations.call_count == 3


def test_transient_status_gives_up_after_max_attempts(
    client: CneClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.post(f"{BASE}/login").mock(return_value=_login_ok())
    stations = respx_mock.get(f"{BASE}/stations").mock(return_value=httpx.Response(503))

    with pytest.raises(CneHttpError, match="503"):
        client.fetch_stations()

    assert stations.call_count == 5


def test_network_errors_are_retried(client: CneClient, respx_mock: respx.MockRouter) -> None:
    respx_mock.post(f"{BASE}/login").mock(return_value=_login_ok())
    stations = respx_mock.get(f"{BASE}/stations").mock(
        side_effect=[
            httpx.ConnectError("boom"),
            httpx.ReadTimeout("slow"),
            httpx.Response(200, json=STATIONS),
        ]
    )

    assert client.fetch_stations().data == STATIONS
    assert stations.call_count == 3


def test_network_error_gives_up_with_http_error(
    client: CneClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.post(f"{BASE}/login").mock(side_effect=httpx.ConnectError("boom"))

    with pytest.raises(CneHttpError, match="ConnectError"):
        client.fetch_stations()


def test_client_error_is_not_retried(client: CneClient, respx_mock: respx.MockRouter) -> None:
    respx_mock.post(f"{BASE}/login").mock(return_value=_login_ok())
    stations = respx_mock.get(f"{BASE}/stations").mock(return_value=httpx.Response(404))

    with pytest.raises(CneHttpError, match="404"):
        client.fetch_stations()

    assert stations.call_count == 1


def test_invalid_json_raises_payload_error(client: CneClient, respx_mock: respx.MockRouter) -> None:
    respx_mock.post(f"{BASE}/login").mock(return_value=_login_ok())
    respx_mock.get(f"{BASE}/stations").mock(return_value=httpx.Response(200, content=b"<html>"))

    with pytest.raises(CnePayloadError):
        client.fetch_stations()


def test_login_without_token_raises_payload_error(
    client: CneClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.post(f"{BASE}/login").mock(return_value=httpx.Response(200, json={"ok": True}))

    with pytest.raises(CnePayloadError):
        client.fetch_stations()


def test_network_error_message_reports_configured_attempts(
    settings: CneSettings, respx_mock: respx.MockRouter
) -> None:
    client = CneClient(settings, wait=wait_none(), max_attempts=2)
    login = respx_mock.post(f"{BASE}/login").mock(side_effect=httpx.ConnectError("boom"))

    with pytest.raises(CneHttpError, match="2 intentos"):
        client.fetch_stations()

    assert login.call_count == 2


# ── User-Agent y Retry-After ─────────────────────────────────────────────────


def test_requests_identify_the_client(client: CneClient, respx_mock: respx.MockRouter) -> None:
    login = respx_mock.post(f"{BASE}/login").mock(return_value=_login_ok())
    stations = respx_mock.get(f"{BASE}/stations").mock(
        return_value=httpx.Response(200, json=STATIONS)
    )

    client.fetch_stations()

    assert login.calls.last.request.headers["user-agent"] == USER_AGENT
    assert stations.calls.last.request.headers["user-agent"] == USER_AGENT
    assert USER_AGENT.startswith("combusCL/")


@pytest.mark.parametrize(
    ("header", "expected"),
    [("7", 7.0), (" 30 ", 30.0), ("0", 0.0), (None, None), ("", None), ("pronto", None)],
)
def test_parse_retry_after_seconds(header: str | None, expected: float | None) -> None:
    assert parse_retry_after(header) == expected


def test_parse_retry_after_http_date() -> None:
    now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)

    assert parse_retry_after("Tue, 15 Dec 2026 12:00:45 GMT", now) == 45.0
    assert parse_retry_after("Tue, 15 Dec 2026 11:00:00 GMT", now) == 0.0  # ya pasó


def _client_with_sleeps(settings: CneSettings) -> tuple[CneClient, list[float]]:
    sleeps: list[float] = []
    return CneClient(settings, wait=wait_none(), sleep=sleeps.append), sleeps


def test_retry_after_is_honored_on_429(settings: CneSettings, respx_mock: respx.MockRouter) -> None:
    client, sleeps = _client_with_sleeps(settings)
    respx_mock.post(f"{BASE}/login").mock(return_value=_login_ok())
    respx_mock.get(f"{BASE}/stations").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "12"}),
            httpx.Response(200, json=STATIONS),
        ]
    )

    assert client.fetch_stations().data == STATIONS
    assert sleeps == [12.0]


def test_retry_after_is_capped(settings: CneSettings, respx_mock: respx.MockRouter) -> None:
    client, sleeps = _client_with_sleeps(settings)
    respx_mock.post(f"{BASE}/login").mock(return_value=_login_ok())
    respx_mock.get(f"{BASE}/stations").mock(
        side_effect=[
            httpx.Response(503, headers={"Retry-After": "86400"}),
            httpx.Response(200, json=STATIONS),
        ]
    )

    client.fetch_stations()

    assert sleeps == [MAX_RETRY_AFTER]


def test_without_retry_after_the_own_backoff_is_used(
    settings: CneSettings, respx_mock: respx.MockRouter
) -> None:
    client, sleeps = _client_with_sleeps(settings)
    respx_mock.post(f"{BASE}/login").mock(return_value=_login_ok())
    respx_mock.get(f"{BASE}/stations").mock(
        side_effect=[httpx.Response(503), httpx.Response(200, json=STATIONS)]
    )

    client.fetch_stations()

    assert sleeps == [0]  # wait_none()
