from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Connection and credential defaults are for local development only."""

    model_config = SettingsConfigDict(extra="ignore")
    env: str = "dev"
    service_name: str = "retrieval"
    log_level: str = "INFO"
    database_url: str = "postgresql+asyncpg://consultant:consultant@localhost:5432/index"
    redis_url: str = "redis://localhost:6379/0"
    models_url: str = "http://localhost:8090"
    nats_url: str = "nats://localhost:4222"
    nats_stream: str = "CONSULTANT"
    events_enabled: bool = True
    auth_dev_mode: bool = False
    act_keys: dict[str, str] = Field(default_factory=dict)
    act_audience: str = "retrieval"
    act_issuer: str = "access"
    embedding_model: str = "bge-m3"
    rerank_model: str = "bge-reranker-v2-m3"
    hnsw_ef_search: int = Field(default=64, ge=1, le=10000)
    lexical_fallback: bool = True
    cleanup_interval_seconds: float = Field(default=30, gt=0)

    @model_validator(mode="after")
    def production(self):
        if self.env != "dev" and (
            self.auth_dev_mode or "consultant:consultant@" in self.database_url
        ):
            raise ValueError("Production requires explicit credentials and AUTH_DEV_MODE=false")
        return self


@lru_cache
def get_settings():
    return Settings()
