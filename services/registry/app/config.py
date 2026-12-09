from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Local connection defaults are for development."""

    model_config = SettingsConfigDict(extra="ignore")

    env: str = "dev"
    log_level: str = "INFO"
    database_url: str = "postgresql+asyncpg://consultant:consultant@localhost:5432/registry"
    evaluation_url: str = "http://localhost:8091"
    nats_url: str = "nats://localhost:4222"
    nats_stream: str = "CONSULTANT"
    events_enabled: bool = True
    auth_dev_mode: bool = False
    act_keys: dict[str, str] = Field(default_factory=dict)
    act_audience: str = "registry"
    act_issuer: str = "access"

    @model_validator(mode="after")
    def production(self):
        if self.env != "dev" and (self.auth_dev_mode or "consultant:consultant@" in self.database_url):
            raise ValueError("Non-dev environments require DATABASE_URL credentials and AUTH_DEV_MODE=false")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
