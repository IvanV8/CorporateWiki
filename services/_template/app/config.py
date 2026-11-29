from functools import lru_cache
from typing import Any

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Настройки сервиса. Все значения — из env, дефолты только для dev."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_name: str = "service"
    env: str = "dev"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://consultant:consultant@localhost:5432/service"
    redis_url: str = "redis://localhost:6379/0"
    nats_url: str = "nats://localhost:4222"

    # --- Auth -------------------------------------------------------------
    # AUTH_DEV_MODE=true разрешает заголовок X-Dev-User (только для разработки).
    auth_dev_mode: bool = True
    # JSON-объект {kid: public_pem} с публичными ключами access-сервиса.
    act_keys: dict[str, Any] = {}
    act_audience: str = "consultant-internal"

    # --- Observability ----------------------------------------------------
    metrics_enabled: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
