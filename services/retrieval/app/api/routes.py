import asyncio
from time import perf_counter
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import JSONResponse

from app.api.auth import Principal, authenticate, require_admin
from app.api.schemas import (
    BatchUpsert,
    CreateNamespace,
    DeleteChunks,
    PlaygroundRequest,
    ReindexHint,
    SearchRequest,
    Swap,
)
from app.db import repository as repo
from app.domain.errors import Problem

router = APIRouter()
User = Annotated[Principal, Depends(authenticate)]
IdempotencyKey = Annotated[UUID | None, Header(alias="Idempotency-Key")]


def require_index(user):
    if not (user.admin or user.service or set(user.roles) & {"ingest", "indexer"}):
        raise Problem(403, "INDEX_WRITE_FORBIDDEN")


def forwarding_headers(request):
    headers = {"X-Trace-Id": request.state.trace_id}
    for name in ("X-Act-Token", "Authorization", "X-Dev-User"):
        if name in request.headers:
            headers[name] = request.headers[name]
    return headers


async def run_search(request, body, user, timeout_ms, playground=False):
    remaining = timeout_ms / 1000 - (perf_counter()-request.state.started_at)
    # Reserve one millisecond for result serialization and sending the response.
    if remaining <= 0.001:
        raise Problem(503, "DEADLINE_EXCEEDED")
    try:
        async with asyncio.timeout(remaining - 0.001):
            result = await request.app.state.search.search(
                body, user, forwarding_headers(request), playground
            )
            result["timings"]["total_ms"] = (perf_counter()-request.state.started_at)*1000
            response = JSONResponse(content=result)
            if perf_counter()-request.state.started_at >= timeout_ms/1000:
                raise Problem(503, "DEADLINE_EXCEEDED")
            return response
    except TimeoutError as exc:
        raise Problem(503, "DEADLINE_EXCEEDED") from exc


@router.post("/v1/search", operation_id="retrieval.search")
async def search(
    body: SearchRequest, request: Request, user: User,
    timeout_ms: Annotated[int, Header(alias="X-Timeout-Ms", ge=1, le=15000)] = 5000,
):
    return await run_search(request, body, user, timeout_ms)


@router.post("/v1/playground", operation_id="retrieval.playground")
async def playground(
    body: PlaygroundRequest, request: Request, user: User,
    timeout_ms: Annotated[int, Header(alias="X-Timeout-Ms", ge=1, le=15000)] = 5000,
):
    require_admin(user)
    return await run_search(request, body, user, timeout_ms, True)


@router.get("/v1/index/namespaces", operation_id="retrieval.listNamespaces")
async def list_namespaces(request: Request, user: User, alias: str | None = None):
    async with request.app.state.sessions() as session:
        return {"items": await repo.list_namespaces(session, user.spaces, alias)}


@router.post("/v1/index/namespaces", operation_id="retrieval.createNamespace", status_code=201)
async def create_namespace(
    body: CreateNamespace, request: Request, user: User, idempotency_key: IdempotencyKey = None,
):
    require_index(user)
    async with request.app.state.sessions() as session, session.begin():
        await repo.bump_revision(session)
        return await repo.idempotent(
            session,
            f"create:{user.id}:{idempotency_key}" if idempotency_key else None,
            {"body": body.model_dump(mode="json"), "spaces": sorted(user.spaces)},
            lambda: repo.create_namespace(session, body, user),
        )


@router.post(
    "/v1/index/namespaces/{namespace}/chunks:batchUpsert",
    operation_id="retrieval.batchUpsertChunks",
)
async def batch_upsert(
    namespace: str, body: BatchUpsert, request: Request, user: User,
    idempotency_key: IdempotencyKey = None,
):
    require_index(user)
    async with request.app.state.sessions() as session, session.begin():
        await repo.bump_revision(session)
        return await repo.idempotent(
            session,
            f"upsert:{user.id}:{namespace}:{idempotency_key}" if idempotency_key else None,
            {"body": body.model_dump(mode="json"), "spaces": sorted(user.spaces)},
            lambda: repo.upsert(
                session, namespace, body, user.spaces, request.app.state.models,
                forwarding_headers(request),
            ),
        )


@router.post(
    "/v1/index/namespaces/{namespace}/chunks:delete", operation_id="retrieval.deleteChunks",
)
async def delete_chunks(namespace: str, body: DeleteChunks, request: Request, user: User):
    require_index(user)
    async with request.app.state.sessions() as session, session.begin():
        await repo.bump_revision(session)
        return await repo.delete_chunks(session, namespace, body, user.spaces)


@router.post("/v1/index/namespaces/{namespace}:swap", operation_id="retrieval.swapNamespace")
async def swap(namespace: str, body: Swap, request: Request, user: User):
    require_index(user)
    async with request.app.state.sessions() as session, session.begin():
        await repo.bump_revision(session)
        return await repo.swap(
            session, namespace, body.alias, body.retain_previous_minutes, user.spaces
        )


@router.delete(
    "/v1/index/namespaces/{namespace}", operation_id="retrieval.dropNamespace", status_code=202,
)
async def drop_namespace(namespace: str, request: Request, user: User):
    require_index(user)
    async with request.app.state.sessions() as session, session.begin():
        await repo.bump_revision(session)
        await repo.drop_namespace(session, namespace, user.spaces)
    return Response(status_code=202)


@router.get("/v1/index/namespaces/{namespace}/stats", operation_id="retrieval.namespaceStats")
async def namespace_stats(namespace: str, request: Request, user: User):
    async with request.app.state.sessions() as session, session.begin():
        return await repo.stats(session, namespace, user.spaces)


@router.post("/v1/index/reindex-hint", operation_id="retrieval.reindexHint", status_code=202)
async def reindex(body: ReindexHint, request: Request, user: User):
    require_index(user)
    async with request.app.state.sessions() as session, session.begin():
        await repo.bump_revision(session)
        await repo.reindex(session, body, user.spaces)
    return Response(status_code=202)
