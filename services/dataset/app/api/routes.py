from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import schemas as s
from app.api.auth import Principal, get_principal
from app.db import repository as repo
from app.db.models import Dataset, Example
from app.db.repository import idempotent, page, visible
from app.db.session import get_session
from app.domain import service
from app.domain.errors import DatasetError
from app.domain.imports import EXAMPLE_FIELDS, ImportFileError, parse_import

router = APIRouter()
Db = Annotated[AsyncSession, Depends(get_session)]
Actor = Annotated[Principal, Depends(get_principal)]
IdempotencyKey = Annotated[uuid.UUID, Header(alias="Idempotency-Key")]


def writer(actor: Principal) -> None:
    if not (actor.admin or "editor" in actor.roles):
        raise DatasetError(403, "FORBIDDEN", "The editor or admin role is required")


def space(actor: Principal) -> str | None:
    return actor.spaces[0] if actor.spaces else None


def dataset_id(value: str) -> uuid.UUID:
    return repo.resource_id(value, "DATASET")


def example_id(value: str) -> uuid.UUID:
    return repo.resource_id(value, "EXAMPLE")


def dataset_payload(dataset: Dataset) -> dict:
    return s.Dataset.model_validate(dataset).model_dump(mode="json")


def example_payload(example: Example) -> dict:
    return s.Example.model_validate(example).model_dump(mode="json")


def trace_id(request: Request) -> str:
    return getattr(request.state, "trace_id", str(uuid.uuid4()))


@router.get("/v1/datasets", operation_id="dataset.listDatasets", response_model=s.DatasetPage)
async def list_datasets(
    actor: Actor,
    db: Db,
    status: Annotated[s.DatasetStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query()] = None,
):
    query = select(Dataset).where(visible(actor.spaces))
    filters: list = [sorted(actor.spaces)]
    if status is not None:
        query = query.where(Dataset.status == status)
        filters.append(status)
    result = await page(db, query, Dataset, limit, cursor, filters)
    result["items"] = [dataset_payload(item) for item in result["items"]]
    return result


@router.post(
    "/v1/datasets", operation_id="dataset.createDataset", status_code=201, response_model=s.Dataset
)
async def create_dataset(actor: Actor, key: IdempotencyKey, body: s.CreateDatasetRequest, db: Db):
    writer(actor)

    async def action() -> dict:
        dataset = await service.create_dataset(db, actor.id, space(actor), body.model_dump(exclude_none=True))
        await db.flush()
        return dataset_payload(dataset)

    payload = await idempotent(db, ("datasets.create", actor.id), key, body.model_dump(), action)
    return JSONResponse(status_code=201, content=payload)


@router.get("/v1/datasets/{datasetId}", operation_id="dataset.getDataset", response_model=s.Dataset)
async def get_dataset(datasetId: str, actor: Actor, db: Db):
    dataset = await repo.get_dataset(db, actor.spaces, dataset_id(datasetId))
    return dataset_payload(dataset)


@router.patch(
    "/v1/datasets/{datasetId}", operation_id="dataset.updateDataset", response_model=s.Dataset
)
async def update_dataset(datasetId: str, actor: Actor, body: s.UpdateDatasetRequest, db: Db):
    writer(actor)
    dataset = await repo.get_dataset(db, actor.spaces, dataset_id(datasetId), lock=True)
    service.update_dataset(dataset, body.model_dump(exclude_unset=True, exclude_none=True))
    await db.flush()
    return dataset_payload(dataset)


@router.delete("/v1/datasets/{datasetId}", operation_id="dataset.deleteDataset", status_code=204)
async def delete_dataset(datasetId: str, actor: Actor, db: Db):
    writer(actor)
    dataset = await repo.get_dataset(db, actor.spaces, dataset_id(datasetId), lock=True)
    await service.delete_dataset(db, dataset)
    await db.flush()
    return Response(status_code=204)


@router.get(
    "/v1/datasets/{datasetId}/examples",
    operation_id="dataset.listExamples",
    response_model=s.ExamplePage,
)
async def list_examples(
    datasetId: str,
    actor: Actor,
    db: Db,
    status: Annotated[s.ExampleStatus | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query()] = None,
):
    dataset = await repo.get_dataset(db, actor.spaces, dataset_id(datasetId))
    query = repo.example_query(actor.spaces).where(Example.dataset_id == dataset.id)
    filters: list = [sorted(actor.spaces), str(dataset.id)]
    if status is not None:
        query = query.where(Example.status == status)
        filters.append(status)
    if q:
        query = query.where(Example.question.ilike(f"%{q}%"))
        filters.append(q)
    result = await page(db, query, Example, limit, cursor, filters)
    result["items"] = [example_payload(item) for item in result["items"]]
    return result


@router.post(
    "/v1/datasets/{datasetId}/examples",
    operation_id="dataset.createExample",
    status_code=201,
    response_model=s.Example,
)
async def create_example(
    datasetId: str, actor: Actor, key: IdempotencyKey, body: s.CreateExampleRequest, db: Db
):
    writer(actor)

    async def action() -> dict:
        dataset = await repo.get_dataset(db, actor.spaces, dataset_id(datasetId), lock=True)
        example = await service.create_example(db, dataset, actor.id, body.model_dump(exclude_none=True))
        await db.flush()
        return example_payload(example)

    payload = await idempotent(
        db, ("examples.create", actor.id, datasetId), key, body.model_dump(), action
    )
    return JSONResponse(status_code=201, content=payload)


@router.get("/v1/examples/{exampleId}", operation_id="dataset.getExample", response_model=s.Example)
async def get_example(exampleId: str, actor: Actor, db: Db):
    example = await repo.get_example(db, actor.spaces, example_id(exampleId))
    return example_payload(example)


@router.patch(
    "/v1/examples/{exampleId}", operation_id="dataset.updateExample", response_model=s.Example
)
async def update_example(
    exampleId: str, request: Request, actor: Actor, body: s.UpdateExampleRequest, db: Db
):
    writer(actor)
    target = example_id(exampleId)
    dataset = await repo.lock_example_dataset(db, actor.spaces, target)
    example = await repo.get_example(db, actor.spaces, target)
    await service.update_example(
        db, dataset, example, actor.id, actor.admin, body.model_dump(exclude_unset=True, exclude_none=True),
        trace_id(request),
    )
    await db.flush()
    return example_payload(example)


@router.delete("/v1/examples/{exampleId}", operation_id="dataset.deleteExample", status_code=204)
async def delete_example(exampleId: str, actor: Actor, db: Db):
    writer(actor)
    target = example_id(exampleId)
    dataset = await repo.lock_example_dataset(db, actor.spaces, target)
    example = await repo.get_example(db, actor.spaces, target)
    await service.delete_example(db, dataset, example)
    await db.flush()
    return Response(status_code=204)


@router.post(
    "/v1/datasets/{datasetId}/import:preview",
    operation_id="dataset.previewImport",
    response_model=s.ImportPreview,
)
async def preview_import(datasetId: str, actor: Actor, body: s.ImportRequest, db: Db):
    writer(actor)
    await repo.get_dataset(db, actor.spaces, dataset_id(datasetId))
    try:
        parsed = parse_import(body.format, body.content_base64)
    except ImportFileError as exc:
        raise DatasetError(422, exc.code, exc.detail) from exc
    return s.ImportPreview(
        columns=parsed.columns,
        total_rows=len(parsed.rows),
        sample=parsed.sample,
        suggested_mapping=parsed.suggested_mapping,
    )


@router.post(
    "/v1/datasets/{datasetId}/import",
    operation_id="dataset.importExamples",
    status_code=202,
    response_model=s.ImportResult,
)
async def import_examples(datasetId: str, actor: Actor, body: s.ImportRequest, db: Db):
    writer(actor)
    dataset = await repo.get_dataset(db, actor.spaces, dataset_id(datasetId), lock=True)
    try:
        parsed = parse_import(body.format, body.content_base64)
    except ImportFileError as exc:
        raise DatasetError(422, exc.code, exc.detail) from exc

    mapping = body.mapping or parsed.suggested_mapping
    unknown = {field for field in mapping.values() if field not in EXAMPLE_FIELDS}
    if unknown:
        raise DatasetError(
            422, "INVALID_MAPPING", f"Unknown example fields: {', '.join(sorted(unknown))}"
        )

    records: list[dict] = []
    errors: list[dict] = []
    skipped = 0
    for row in parsed.rows:
        if row.error is not None:
            errors.append({"row": row.number, "message": row.error})
            continue
        record: dict = {}
        for column, field in mapping.items():
            value = row.values.get(column)
            if isinstance(value, str):
                value = value.strip()
            if value not in (None, ""):
                record[field] = value
        question = str(record.get("question") or "")
        answer = str(record.get("reference_answer") or "")
        if not question and not answer:
            skipped += 1
            continue
        if not question or not answer:
            errors.append({"row": row.number, "message": "question and reference_answer are required"})
            continue
        record["question"], record["reference_answer"] = question, answer
        records.append(record)

    created = await service.import_examples(db, dataset, actor.id, records)
    skipped += len(records) - created
    return {"created": created, "skipped": skipped, "errors": errors}
