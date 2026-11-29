from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Connection and credential defaults are exclusively for local development."""

    model_config = SettingsConfigDict(extra="ignore")
    env: str = "dev"
    service_name: str = "documents"
    log_level: str = "INFO"
    database_url: str = "postgresql+asyncpg://consultant:consultant@localhost:5432/docs"
    nats_url: str = "nats://localhost:4222"
    nats_stream: str = "CONSULTANT"
    s3_endpoint_url: str = "http://localhost:5000"
    s3_region: str = "us-east-1"
    s3_access_key: str = "dev"
    s3_secret_key: str = "dev"  # noqa: S105 - local development default; rejected outside dev.
    auth_dev_mode: bool = False
    act_keys: dict[str, str] = {}
    act_audience: str = "documents"
    act_issuer: str = "access"
    events_enabled: bool = True

    @model_validator(mode="after")
    def production(self):
        if self.env != "dev":
            if self.auth_dev_mode or self.s3_access_key == "dev" or self.s3_secret_key == "dev":  # noqa: S105
                raise ValueError("Production requires S3 credentials and AUTH_DEV_MODE=false")
            if "consultant:consultant@" in self.database_url:
                raise ValueError("Production requires DATABASE_URL credentials")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
