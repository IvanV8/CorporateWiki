from functools import lru_cache

from pydantic import Field, FiniteFloat, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Local connection defaults are for development."""

    model_config = SettingsConfigDict(extra="ignore")

    env: str = "dev"
    log_level: str = "INFO"
    database_url: str = "postgresql+asyncpg://consultant:consultant@localhost:5432/training"
    dataset_url: str = "http://localhost:8088"
    nats_url: str = "nats://localhost:4222"
    nats_stream: str = "CONSULTANT"
    events_enabled: bool = True
    auth_dev_mode: bool = False
    act_keys: dict[str, str] = Field(default_factory=dict)
    act_audience: str = "training"
    act_issuer: str = "access"
    gpu_name: str = "AMD Radeon RX 6800 XT"
    gpu_memory_gb: FiniteFloat = Field(default=16, ge=0)
    training_step_interval: FiniteFloat = Field(default=0.5, gt=0)
    sse_poll_interval: FiniteFloat = Field(default=0.1, gt=0)

    @model_validator(mode="after")
    def production(self):
        if self.env != "dev" and (
            self.auth_dev_mode or "consultant:consultant@" in self.database_url
        ):
            raise ValueError("Non-dev environments require DATABASE_URL credentials and AUTH_DEV_MODE=false")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
