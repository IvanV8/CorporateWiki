from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ModelConfig(BaseModel):
    id: str
    kind: Literal["chat", "embedding", "rerank"]
    runtime: Literal["vllm", "ollama", "tei", "mock"]
    url: str
    capabilities: list[Literal["stream", "json_mode", "tools"]] = Field(default_factory=list)
    context_window: int = Field(default=32768, gt=0)
    dimension: int | None = Field(default=None, gt=0)
    is_default: bool = False
    max_batch: int = Field(default=128, gt=0)
    enabled: bool = True
    status: Literal["ready", "loading", "degraded", "down"] = "ready"

    @model_validator(mode="after")
    def validate_config(self):
        parsed = urlsplit(self.url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("model URL must be an HTTP runtime address")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("model URL must not contain credentials, query or fragment")
        if self.kind == "embedding" and self.dimension is None:
            raise ValueError("embedding model requires dimension")
        if "max_batch" not in self.model_fields_set:
            self.max_batch = {"chat": 1, "embedding": 128, "rerank": 100}[self.kind]
        return self


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")
    service_name: str = "models"
    log_level: str = "INFO"
    models_config: list[ModelConfig] = Field(default_factory=list)
    # Local infrastructure defaults for development only. No runtime default URL.
    redis_url: str = "redis://localhost:6379/0"
    nats_url: str = "nats://localhost:4222"
    auth_dev_mode: bool = False
    act_keys: dict[str, str] = Field(default_factory=dict)
    act_audience: str = "models"
    act_issuer: str | None = None
    rate_limit_rps: int = Field(default=10, gt=0)
    ttft_seconds: float = Field(default=20, gt=0)
    total_timeout_seconds: float = Field(default=120, gt=0)
    embedding_ttl_seconds: int = 30 * 24 * 60 * 60
    usage_flush_seconds: float = Field(default=5, gt=0)

    @model_validator(mode="after")
    def unique_models(self):
        ids = [model.id for model in self.models_config]
        if len(ids) != len(set(ids)):
            raise ValueError("model ids must be unique")
        return self
