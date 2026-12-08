from typing import Protocol
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

from app.domain.errors import Problem


class DatasetSnapshot(BaseModel):
    version: int = Field(ge=1, strict=True)
    examples_approved: int = Field(ge=0, strict=True)


class DatasetReader(Protocol):
    async def get_dataset(self, dataset_id: str, headers: dict[str, str]) -> DatasetSnapshot | None: ...


class DatasetClient:
    def __init__(self, http: httpx.AsyncClient, base_url: str):
        self.http = http
        self.base_url = base_url.rstrip("/")

    async def get_dataset(self, dataset_id: str, headers: dict[str, str]) -> DatasetSnapshot | None:
        if dataset_id in {"", ".", ".."}:
            return None
        url = f"{self.base_url}/v1/datasets/{quote(dataset_id, safe='')}"
        try:
            response = await self.http.get(url, headers=headers)
            if response.status_code == 404:
                return None
            if response.status_code == 401:
                raise Problem(401, "DATASET_UNAUTHORIZED")
            if response.status_code == 403:
                raise Problem(403, "DATASET_FORBIDDEN")
            response.raise_for_status()
            return DatasetSnapshot.model_validate_json(response.content)
        except (httpx.HTTPError, ValueError) as exc:
            raise Problem(503, "DATASET_UNAVAILABLE") from exc
