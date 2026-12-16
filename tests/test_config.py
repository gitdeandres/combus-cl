import pytest

from combus.config import CneSettings

ENV = {
    "CNE_BASE_URL": "https://example.test",
    "CNE_LOGIN_PATH": "/login",
    "CNE_STATIONS_PATH": "/stations",
    "CNE_EMAIL": "user@example.test",
    "CNE_PASSWORD": "secret",
}


def test_cne_settings_load_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    settings = CneSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert settings.cne_login_path == "/login"
    assert settings.cne_password.get_secret_value() == "secret"
    assert "secret" not in repr(settings)


def test_cne_settings_require_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ENV:
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ValueError):
        CneSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
