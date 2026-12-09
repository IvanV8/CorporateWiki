from typing import Literal, Protocol
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

from app.domain.errors import Problem


class EvaluationMetrics(BaseModel):
    accuracy: float | None = Field(default=None, ge=0, le=1, strict=True)
    groundedness: float | None = Field(default=None, ge=0, le=1, strict=True)
    citation_quality: float | None = Field(default=None, ge=0, le=1, strict=True)


class EvaluationRun(BaseModel):
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    metrics: EvaluationMetrics = Field(default_factory=EvaluationMetrics)


class EvaluationReader(Protocol):
    async def get_run(self, evaluation_id: str, headers: dict[str, str]) -> EvaluationRun | None: ...


class EvaluationClient:
    def __init__(self, http: httpx.AsyncClient, base_url: str):
        self.http = http
        self.base_url = base_url.rstrip("/")

    async def get_run(self, evaluation_id: str, headers: dict[str, str]) -> EvaluationRun | None:
        if evaluation_id in {"", ".", ".."}:
            return None

        url = f"{self.base_url}/v1/evaluations/{quote(evaluation_id, safe='')}"
        try:
            response = await self.http.get(url, headers=headers)
            if response.status_code == 404:
                return None
            if response.status_code == 401:
                raise Problem(401, "EVALUATION_UNAUTHORIZED")
            if response.status_code == 403:
                raise Problem(403, "EVALUATION_FORBIDDEN")
            response.raise_for_status()
            return EvaluationRun.model_validate_json(response.content)
        except (httpx.HTTPError, ValueError) as exc:
            raise Problem(503, "EVALUATION_UNAVAILABLE") from exc
