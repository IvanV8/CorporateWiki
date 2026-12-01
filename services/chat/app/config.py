from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Connection and credential defaults are for local development only."""

    model_config = SettingsConfigDict(extra="ignore")
    env: str = "dev"
    service_name: str = "chat"
    log_level: str = "INFO"
    database_url: str = "postgresql+asyncpg://consultant:consultant@localhost:5432/chat"
    retrieval_url: str = "http://localhost:8084"
    models_url: str = "http://localhost:8090"
    documents_url: str = "http://localhost:8082"
    redis_url: str = "redis://localhost:6379/0"
    nats_url: str = "nats://localhost:4222"
    nats_stream: str = "CONSULTANT"
    model: str = "qwen2.5-14b-instruct"
    auth_dev_mode: bool = False
    act_keys: dict[str, str] = Field(default_factory=dict)
    act_audience: str = "chat"
    act_issuer: str = "access"
    events_enabled: bool = True

    @model_validator(mode="after")
    def production(self):
        if self.env != "dev":
            if self.auth_dev_mode or "consultant:consultant@" in self.database_url:
                raise ValueError("Production requires DATABASE_URL credentials and AUTH_DEV_MODE=false")
        return self


@lru_cache
def get_settings():
    return Settings()
