from typing import Protocol
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

from app.domain.errors import Problem


class DatasetSnapshot(BaseModel):
    version: int = Field(ge=1, strict=True)
    examples_approved: int = Field(ge=0, strict=True)


class DatasetExample(BaseModel):
    question: str
    reference_answer: str
    bad_answer: str | None = None
    source_document: str | None = None
    status: str | None = None


class ExamplePage(BaseModel):
    items: list[DatasetExample]
    next_cursor: str | None = None


class DatasetReader(Protocol):
    async def get_dataset(self, dataset_id: str, headers: dict[str, str]) -> DatasetSnapshot | None: ...

    async def list_approved_examples(
        self, dataset_id: str, headers: dict[str, str], sample_size: int
    ) -> list[DatasetExample] | None: ...


class DatasetClient:
    def __init__(self, http: httpx.AsyncClient, base_url: str):
        self.http = http
        self.base_url = base_url.rstrip("/")

    async def get_dataset(self, dataset_id: str, headers: dict[str, str]) -> DatasetSnapshot | None:
        return await self._get(dataset_id, headers, DatasetSnapshot)

    async def list_approved_examples(
        self, dataset_id: str, headers: dict[str, str], sample_size: int
    ) -> list[DatasetExample] | None:
        params: dict[str, str | int] = {"status": "approved", "limit": 200}
        examples: list[DatasetExample] = []
        seen_cursors: set[str] = set()
        while len(examples) < sample_size:
            page = await self._get(dataset_id, headers, ExamplePage, "/examples", params)
            if page is None:
                return None
            examples.extend(example for example in page.items if example.status in (None, "approved"))
            if len(examples) >= sample_size or page.next_cursor is None:
                break
            if page.next_cursor in seen_cursors:
                raise Problem(503, "DATASET_UNAVAILABLE")
            seen_cursors.add(page.next_cursor)
            params["cursor"] = page.next_cursor
        return examples[:sample_size]

    async def _get[Snapshot: BaseModel](
        self,
        dataset_id: str,
        headers: dict[str, str],
        schema: type[Snapshot],
        suffix: str = "",
        params: dict[str, str | int] | None = None,
    ) -> Snapshot | None:
        if dataset_id in {"", ".", ".."}:
            return None
        try:
            url = f"{self.base_url}/v1/datasets/{quote(dataset_id, safe='')}{suffix}"
            response = await self.http.get(url, headers=headers, params=params)
            if response.status_code == 404:
                return None
            if response.status_code == 401:
                raise Problem(401, "DATASET_UNAUTHORIZED")
            if response.status_code == 403:
                raise Problem(403, "DATASET_FORBIDDEN")
            response.raise_for_status()
            return schema.model_validate_json(response.content)
        except (httpx.HTTPError, ValueError) as exc:
            raise Problem(503, "DATASET_UNAVAILABLE") from exc
