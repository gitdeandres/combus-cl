from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: SecretStr


class CneSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    cne_base_url: str
    cne_login_path: str
    cne_stations_path: str
    cne_email: str
    cne_password: SecretStr
