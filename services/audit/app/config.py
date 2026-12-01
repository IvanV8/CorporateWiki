from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")
    # Local dev infrastructure defaults. Override credentials in production.
    database_url: str = "postgresql+asyncpg://consultant:consultant@localhost:5432/audit"
    nats_url: str = "nats://localhost:4222"
    nats_stream: str = "CONSULTANT"
    redis_url: str = "redis://localhost:6379/0"
    auth_dev_mode: bool = False
    act_keys: dict[str, str] = Field(default_factory=dict)
    act_audience: str = "audit"
    act_issuer: str | None = None
    audit_retention_days: int = Field(default=365, ge=1)
    retry_path: str = "./var/audit-retry.sqlite3"
    log_level: str = "INFO"
    s3_endpoint_url: str | None = None
    s3_bucket: str = "audit-exports"
    s3_region: str = "us-east-1"
    # boto3 reads AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY from env.

    @model_validator(mode="after")
    def own_database(self):
        if make_url(self.database_url).database != "audit":
            raise ValueError("audit must connect only to its own database")
        return self
