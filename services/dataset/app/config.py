from functools import lru_cache
from typing import Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    """Local connection defaults are for development."""

    model_config = SettingsConfigDict(extra="ignore")

    env: str = "dev"
    log_level: str = "INFO"
    database_url: str = "postgresql+asyncpg://consultant:consultant@localhost:5432/dataset"
    nats_url: str = "nats://localhost:4222"
    nats_stream: str = "CONSULTANT"
    events_enabled: bool = True

    auth_dev_mode: bool = False
    act_keys: dict[str, str] = Field(default_factory=dict)
    act_issuer: str = "access"
    act_audience: str = "dataset"

    @model_validator(mode="after")
    def production_settings(self) -> Self:
        if self.env != "dev":
            if self.auth_dev_mode:
                raise ValueError("AUTH_DEV_MODE must be false outside development")
            url = make_url(self.database_url)
            if url.username == "consultant" and url.password == "consultant":  # noqa: S105
                raise ValueError("DATABASE_URL must use deployment credentials outside development")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
