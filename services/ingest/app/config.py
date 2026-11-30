from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All credential defaults are exclusively for local development."""
    model_config = SettingsConfigDict(extra='ignore')
    env: str = 'dev'
    log_level: str = 'INFO'
    database_url: str = 'postgresql+asyncpg://consultant:consultant@localhost:5432/ingest'
    redis_url: str = 'redis://localhost:6379/5'
    nats_url: str = 'nats://localhost:4222'
    nats_stream: str = 'CONSULTANT'
    s3_endpoint_url: str = 'http://localhost:9000'
    s3_access_key: str = 'test'
    s3_secret_key: str = 'test'
    s3_bucket: str = 'docs'
    s3_region: str = 'us-east-1'
    documents_url: str = 'http://localhost:8082'
    retrieval_url: str = 'http://localhost:8084'
    models_url: str = 'http://localhost:8090'
    documents_token: str = ''
    retrieval_token: str = ''
    models_token: str = ''
    embedding_model: str = 'bge-m3'
    embed_concurrency: int = Field(default=2, ge=1)
    max_file_bytes: int = 100 * 1024 * 1024
    auth_dev_mode: bool = False
    act_keys: dict[str, str] = {}
    act_audience: str = 'ingest'
    act_issuer: str = 'access'
    events_enabled: bool = True

    @model_validator(mode='after')
    def production(self):
        if self.env != 'dev':
            if self.auth_dev_mode or self.s3_access_key == 'test' or self.s3_secret_key == 'test':
                raise ValueError('Production requires credentials and AUTH_DEV_MODE=false')
            if 'consultant:consultant@' in self.database_url:
                raise ValueError('Production requires DATABASE_URL credentials')
            if not all((self.documents_token, self.retrieval_token, self.models_token)):
                raise ValueError('Production requires service act tokens for each audience')
        return self

@lru_cache
def get_settings():
    return Settings()
