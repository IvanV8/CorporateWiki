from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment settings; localhost defaults are for development only."""
    model_config = SettingsConfigDict(extra="ignore")
    env: str = "dev"
    log_level: str = "INFO"
    redis_url: str = "redis://localhost:6379/0"
    access_url: str = "http://localhost:8081"
    documents_url: str = "http://localhost:8082"
    chat_url: str = "http://localhost:8083"
    retrieval_url: str = "http://localhost:8084"
    ingest_url: str = "http://localhost:8085"
    audit_url: str = "http://localhost:8087"
    models_url: str = "http://localhost:8086"
    dataset_url: str = "http://localhost:8088"
    training_url: str = "http://localhost:8089"
    evaluation_url: str = "http://localhost:8091"
    registry_url: str = "http://localhost:8092"
    allowed_origins: list[str] = ["https://consultant.corp.local", "http://localhost:3000"]
    oidc_enabled: bool = False
    dev_users: str = ""  # Dev-only username:password:roles entries, separated by semicolons.
    auth_dev_mode: bool = False
    act_keys: dict[str, str] = {}
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_redirect_uri: str = "https://consultant.corp.local/v1/auth/callback"
    session_ttl: int = 28800
    refresh_ttl: int = 2592000
    upstream_retry_after: int = 3
    access_client_cert: str | None = None
    access_client_key: str | None = None
    internal_ca: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
