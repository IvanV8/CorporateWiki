from typing import Protocol, TypeVar
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

from app.domain.errors import Problem

ResponseModel = TypeVar("ResponseModel", bound=BaseModel)


class DatasetSnapshot(BaseModel):
    version: int = Field(ge=1, strict=True)
    examples_approved: int = Field(ge=0, strict=True)


class DatasetExample(BaseModel):
    question: str
    reference_answer: str
    source_document: str | None = None
    source_version: str | None = None
    category: str | None = None
    department: str | None = None


class DatasetExamplePage(BaseModel):
    items: list[DatasetExample]


class DatasetReader(Protocol):
    async def get_dataset(self, dataset_id: str, headers: dict[str, str]) -> DatasetSnapshot | None: ...

    async def get_approved_examples(
        self, dataset_id: str, headers: dict[str, str]
    ) -> list[dict[str, str]]: ...


class DatasetClient:
    def __init__(self, http: httpx.AsyncClient, base_url: str):
        self.http = http
        self.base_url = base_url.rstrip("/")

    async def get_dataset(self, dataset_id: str, headers: dict[str, str]) -> DatasetSnapshot | None:
        return await self._get(dataset_id, headers, DatasetSnapshot)

    async def get_approved_examples(self, dataset_id: str, headers: dict[str, str]) -> list[dict[str, str]]:
        page = await self._get(
            dataset_id,
            headers,
            DatasetExamplePage,
            suffix="/examples",
            params={"status": "approved", "limit": 200},
        )
        if page is None:
            raise Problem(422, "DATASET_NOT_FOUND")
        return [example.model_dump(exclude_none=True) for example in page.items]

    async def _get(
        self,
        dataset_id: str,
        headers: dict[str, str],
        model: type[ResponseModel],
        *,
        suffix: str = "",
        params: dict[str, str | int] | None = None,
    ) -> ResponseModel | None:
        if dataset_id in {"", ".", ".."}:
            return None
        url = f"{self.base_url}/v1/datasets/{quote(dataset_id, safe='')}{suffix}"
        try:
            response = await self.http.get(url, headers=headers, params=params)
            if response.status_code == 404:
                return None
            if response.status_code == 401:
                raise Problem(401, "DATASET_UNAUTHORIZED")
            if response.status_code == 403:
                raise Problem(403, "DATASET_FORBIDDEN")
            response.raise_for_status()
            return model.model_validate_json(response.content)
        except (httpx.HTTPError, ValueError) as exc:
            raise Problem(503, "DATASET_UNAVAILABLE") from exc
