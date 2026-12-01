from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")
    env: str = "dev"
    log_level: str = "INFO"
    # Development defaults only. Production must explicitly configure the database.
    database_url: str = "postgresql+asyncpg://consultant:consultant@localhost:5432/access"
    redis_url: str = "redis://localhost:6379/0"
    nats_url: str = "nats://localhost:4222"
    nats_stream: str = "CONSULTANT"
    auth_dev_mode: bool = False
    act_audience: Literal["consultant-internal"] = "consultant-internal"
    act_keys: dict[str, str] = Field(default_factory=dict)
    # JSON {kid: private PEM}; secrets never get written to signing_keys.
    act_private_keys: dict[str, str] = Field(default_factory=dict)
    act_signing_kid: str | None = None
    gateway_identities: list[str] = Field(default_factory=lambda: ["gateway"])
    scope_cache_backend: Literal["memory", "redis"] = "redis"
    relay_enabled: bool = True
    relay_interval_seconds: float = Field(default=1, gt=0)

    @model_validator(mode="after")
    def validate_environment(self):
        if self.env != "dev":
            if "database_url" not in self.model_fields_set:
                raise ValueError("DATABASE_URL must be explicit outside dev")
            if self.scope_cache_backend == "memory":
                raise ValueError("In-memory scope cache is only allowed in dev")
        if self.database_url.rsplit("/", 1)[-1].split("?", 1)[0] != "access":
            raise ValueError("Access service must use its own database named access")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
