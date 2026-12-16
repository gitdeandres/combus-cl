from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    cne_base_url: str
    cne_login_path: str
    cne_stations_path: str
    cne_email: str
    cne_password: SecretStr
    database_url: SecretStr
