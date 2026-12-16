import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from pydantic import SecretStr, ValidationError
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)
from tenacity.wait import wait_base

from combus import __version__
from combus.cne.models import CnePayloadError, LoginResponse
from combus.config import CneSettings

TIMEOUT = httpx.Timeout(connect=30.0, read=120.0, write=30.0, pool=30.0)
MAX_ATTEMPTS = 5  # 1 intento + hasta 4 reintentos
MAX_RETRY_AFTER = 60.0  # tope de espera ante un `Retry-After` (s)
USER_AGENT = f"combusCL/{__version__}"


class CneError(Exception):
    """Error al comunicarse con la API del CNE."""


class CneAuthError(CneError):
    """Credenciales o token rechazados."""


class CneHttpError(CneError):
    """Respuesta HTTP no exitosa, o error de red tras agotar los reintentos."""


class _TransientHttpError(CneHttpError):
    """5xx o 429: se reintenta."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    """Segundos de espera pedidos por la cabecera `Retry-After` (entero o fecha HTTP)."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (moment - (now or datetime.now(UTC))).total_seconds())


class _WaitRetryAfter(wait_base):
    """Respeta `Retry-After` (con tope); en cualquier otro caso usa el backoff propio."""

    def __init__(self, fallback: wait_base) -> None:
        self._fallback = fallback

    def __call__(self, retry_state: RetryCallState) -> float:
        outcome = retry_state.outcome
        exc = outcome.exception() if outcome is not None else None
        if isinstance(exc, _TransientHttpError) and exc.retry_after is not None:
            return min(exc.retry_after, MAX_RETRY_AFTER)
        return self._fallback(retry_state)


@dataclass(frozen=True)
class StationsDownload:
    sha256: str
    data: object


def _is_transient(exc: BaseException) -> bool:
    return isinstance(exc, httpx.TransportError | _TransientHttpError)


class CneClient:
    def __init__(
        self,
        settings: CneSettings,
        *,
        http: httpx.Client | None = None,
        wait: wait_base | None = None,
        max_attempts: int = MAX_ATTEMPTS,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._login_path = settings.cne_login_path
        self._stations_path = settings.cne_stations_path
        self._email = settings.cne_email
        self._password: SecretStr = settings.cne_password
        self._http = http or httpx.Client(base_url=settings.cne_base_url, timeout=TIMEOUT)
        self._max_attempts = max_attempts
        fallback = wait if wait is not None else wait_exponential_jitter(initial=1, max=30)
        retrying_options: dict[str, Any] = {} if sleep is None else {"sleep": sleep}
        self._retrying = Retrying(
            stop=stop_after_attempt(max_attempts),
            wait=_WaitRetryAfter(fallback),
            retry=retry_if_exception(_is_transient),
            reraise=True,
            **retrying_options,
        )
        self._token: SecretStr | None = None

    def __enter__(self) -> "CneClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def fetch_stations(self) -> StationsDownload:
        """Descarga las estaciones. Ante un 401 renueva el token una sola vez."""
        if self._token is None:
            self._login()
        response = self._get_stations()
        if response.status_code == 401:
            self._login()
            response = self._get_stations()
            if response.status_code == 401:
                raise CneAuthError("El CNE rechazó el token recién emitido")
        _ensure_success(response)

        body = response.content
        try:
            data: Any = json.loads(body)
        except ValueError as exc:
            raise CnePayloadError("La respuesta del CNE no es JSON válido") from exc
        return StationsDownload(sha256=hashlib.sha256(body).hexdigest(), data=data)

    def _login(self) -> None:
        response = self._send(
            "POST",
            self._login_path,
            data={"email": self._email, "password": self._password.get_secret_value()},
        )
        if response.status_code in (401, 403, 422):
            raise CneAuthError(f"Credenciales rechazadas por el CNE (HTTP {response.status_code})")
        _ensure_success(response)
        try:
            self._token = LoginResponse.model_validate_json(response.content).token
        except ValidationError as exc:
            raise CnePayloadError("La respuesta de login no incluye un token") from exc

    def _get_stations(self) -> httpx.Response:
        assert self._token is not None
        return self._send(
            "GET",
            self._stations_path,
            headers={"Authorization": f"Bearer {self._token.get_secret_value()}"},
        )

    def _send(
        self,
        method: str,
        path: str,
        *,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        try:
            return self._retrying(self._once, method, path, data, headers)
        except httpx.TransportError as exc:
            raise CneHttpError(
                f"Error de red tras {self._max_attempts} intentos: {type(exc).__name__}"
            ) from exc

    def _once(
        self,
        method: str,
        path: str,
        data: dict[str, str] | None,
        headers: dict[str, str] | None,
    ) -> httpx.Response:
        response = self._http.request(
            method, path, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})}
        )
        if response.status_code == 429 or response.status_code >= 500:
            raise _TransientHttpError(
                f"HTTP {response.status_code} del CNE",
                retry_after=parse_retry_after(response.headers.get("Retry-After")),
            )
        return response


def _ensure_success(response: httpx.Response) -> None:
    if not response.is_success:
        raise CneHttpError(f"HTTP {response.status_code} del CNE")
