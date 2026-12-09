from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from pydantic.json_schema import SkipJsonSchema

from app.api.auth import Admin, User, evaluation_headers
from app.api.schemas import (
    ActiveDeployment,
    ActiveList,
    DeploymentPage,
    DeployModelRequest,
    ModelKind,
    ModelPage,
    ModelStatus,
    ModelVersion,
    ProblemResponse,
    RegisterModelRequest,
    RegistryMeta,
    RollbackRequest,
)
from app.domain.errors import Problem
from app.domain.service import RegistryService

router = APIRouter(prefix="/v1/registry", tags=["registry"])
IdempotencyKey = Annotated[UUID, Header(alias="Idempotency-Key")]
Limit = Annotated[int, Query(ge=1, le=200)]
PROBLEM_RESPONSE = {
    "description": "Ошибка RFC 7807",
    "content": {"application/problem+json": {"schema": ProblemResponse.model_json_schema()}},
}
META = RegistryMeta(
    aliases=["consultant"],
    base_models=["Qwen/Qwen2.5-7B-Instruct", "Qwen/Qwen2.5-14B-Instruct"],
    statuses=["registered", "evaluated", "deployed", "retired"],
)


@router.get(
    "/models",
    operation_id="registry.listModels",
    response_model=ModelPage,
    response_model_exclude_none=True,
    responses={401: PROBLEM_RESPONSE, 422: PROBLEM_RESPONSE},
)
async def list_models(
    request: Request,
    user: User,
    kind: ModelKind | None = None,
    status: ModelStatus | None = None,
    limit: Limit = 50,
    cursor: str | None = None,
):
    async with request.app.state.sessions() as db:
        page = await RegistryService(db).list_models(kind=kind, status=status, limit=limit, cursor=cursor)
        return ModelPage.model_validate(page)


@router.post(
    "/models",
    operation_id="registry.registerModel",
    status_code=201,
    response_model=ModelVersion,
    response_model_exclude_none=True,
    responses={status: PROBLEM_RESPONSE for status in (401, 403, 409, 422, 503)},
)
async def register_model(body: RegisterModelRequest, request: Request, user: User, key: IdempotencyKey):
    state = request.app.state
    headers = evaluation_headers(request, user)

    async def fetch_evaluation(evaluation_id: str):
        return await state.evaluation.get_run(evaluation_id, headers)

    async with state.sessions() as db:
        return await RegistryService(db, traceparent=request.state.traceparent).register(
            **body.model_dump(exclude_unset=True),
            actor=user.id,
            idempotency_key=key,
            fetch_evaluation=fetch_evaluation,
        )


@router.get(
    "/models/{modelVersionId}",
    operation_id="registry.getModel",
    response_model=ModelVersion,
    response_model_exclude_none=True,
    responses={401: PROBLEM_RESPONSE, 404: PROBLEM_RESPONSE},
)
async def get_model(modelVersionId: str, request: Request, user: User):
    async with request.app.state.sessions() as db:
        return ModelVersion.model_validate(await RegistryService(db).get_model(modelVersionId))


@router.post(
    "/models/{modelVersionId}:deploy",
    operation_id="registry.deployModel",
    response_model=ActiveDeployment,
    response_model_exclude_none=True,
    responses={status: PROBLEM_RESPONSE for status in (401, 403, 404, 409, 422)},
)
async def deploy_model(
    modelVersionId: str,
    request: Request,
    user: Admin,
    body: DeployModelRequest | SkipJsonSchema[None] = None,
):
    if body is None and await request.body():
        raise Problem(422, "VALIDATION_ERROR")
    async with request.app.state.sessions() as db:
        return await RegistryService(db, traceparent=request.state.traceparent).deploy(
            model_version_id=modelVersionId, actor=user.id, note=body.note if body else None
        )


@router.post(
    "/models/{modelVersionId}:retire",
    operation_id="registry.retireModel",
    response_model=ModelVersion,
    response_model_exclude_none=True,
    responses={401: PROBLEM_RESPONSE, 404: PROBLEM_RESPONSE, 409: PROBLEM_RESPONSE},
)
async def retire_model(modelVersionId: str, request: Request, user: User):
    async with request.app.state.sessions() as db:
        return ModelVersion.model_validate(await RegistryService(db).retire(modelVersionId))


@router.get(
    "/deployments",
    operation_id="registry.listDeployments",
    response_model=DeploymentPage,
    response_model_exclude_none=True,
    responses={401: PROBLEM_RESPONSE, 422: PROBLEM_RESPONSE},
)
async def list_deployments(
    request: Request, user: User, alias: str | None = None, limit: Limit = 50, cursor: str | None = None
):
    async with request.app.state.sessions() as db:
        page = await RegistryService(db).list_deployments(alias=alias, limit=limit, cursor=cursor)
        return DeploymentPage.model_validate(page)


@router.post(
    "/deployments",
    operation_id="registry.rollback",
    response_model=ActiveDeployment,
    response_model_exclude_none=True,
    responses={401: PROBLEM_RESPONSE, 403: PROBLEM_RESPONSE, 409: PROBLEM_RESPONSE, 422: PROBLEM_RESPONSE},
)
async def rollback(body: RollbackRequest, request: Request, user: Admin, key: IdempotencyKey):
    async with request.app.state.sessions() as db:
        return await RegistryService(db, traceparent=request.state.traceparent).rollback(
            alias=body.alias, actor=user.id, idempotency_key=key, to_version_id=body.to_version_id
        )


@router.get(
    "/active",
    operation_id="registry.listActive",
    response_model=ActiveList,
    response_model_exclude_none=True,
    responses={401: PROBLEM_RESPONSE},
)
async def list_active(request: Request, user: User):
    async with request.app.state.sessions() as db:
        return await RegistryService(db).list_active()


@router.get(
    "/meta",
    operation_id="registry.getMeta",
    response_model=RegistryMeta,
    responses={401: PROBLEM_RESPONSE},
)
async def meta(user: User):
    return META
