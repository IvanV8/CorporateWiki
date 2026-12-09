import hashlib
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse

from app.api.auth import Principal, authenticate, dataset_headers
from app.api.schemas import CreateRunRequest, EvalMeta, ProblemResponse, ResultCase, ResultPage, Run, RunPage
from app.api.streaming import stream_events
from app.db.repository import cancel_run, create_run, get_run, idempotency, list_results, list_runs
from app.domain.errors import Problem
from app.domain.scoring import Status, Verdict

router = APIRouter(tags=["evaluations"])
User = Annotated[Principal, Depends(authenticate)]
Key = Annotated[UUID, Header(alias="Idempotency-Key")]
Limit = Annotated[int, Query(ge=1, le=200)]
PROBLEM_RESPONSE = {
    "description": "Ошибка RFC 7807",
    "content": {"application/problem+json": {"schema": ProblemResponse.model_json_schema()}},
}

META = EvalMeta(
    models=[
        {"id": "Qwen/Qwen2.5-7B-Instruct", "label": "Qwen2.5 7B Instruct", "kind": "base"},
        {"id": "Qwen/Qwen2.5-14B-Instruct", "label": "Qwen2.5 14B Instruct", "kind": "base"},
        {"id": "qwen2.5-7b-qlora-v1", "label": "Qwen2.5 7B QLoRA v1", "kind": "adapter"},
    ],
    metrics=[
        {"id": "accuracy", "label": "Точность", "description": "Доля верных ответов кандидата."},
        {
            "id": "baseline_accuracy",
            "label": "Точность базовой модели",
            "description": "Доля верных ответов базовой модели.",
        },
        {
            "id": "groundedness",
            "label": "Опора на источники",
            "description": "Доля верных ответов кандидата с указанным документом-источником.",
        },
        {
            "id": "baseline_groundedness",
            "label": "Опора базовой модели на источники",
            "description": "Доля верных ответов базовой модели с указанным документом-источником.",
        },
        {
            "id": "citation_quality",
            "label": "Качество ссылок",
            "description": "Доля верных ответов кандидата среди вопросов с документом-источником.",
        },
    ],
)


@router.get(
    "/v1/evaluations",
    operation_id="evaluation.listRuns",
    response_model=RunPage,
    response_model_exclude_none=True,
    responses={401: PROBLEM_RESPONSE, 422: PROBLEM_RESPONSE},
)
async def evaluations(
    request: Request, user: User, status: Status | None = None, limit: Limit = 50, cursor: str | None = None
):
    async with request.app.state.sessions() as db:
        rows, next_cursor = await list_runs(db, user.id, status, limit, cursor)
        return RunPage(items=[Run.model_validate(row) for row in rows], next_cursor=next_cursor)


@router.post(
    "/v1/evaluations",
    operation_id="evaluation.createRun",
    status_code=201,
    response_model=Run,
    response_model_exclude_none=True,
    responses={401: PROBLEM_RESPONSE, 422: PROBLEM_RESPONSE},
)
async def enqueue(body: CreateRunRequest, request: Request, user: User, key: Key):
    state = request.app.state
    digest = hashlib.sha256(body.model_dump_json().encode()).hexdigest()

    async with state.sessions() as db, db.begin():
        existing = await idempotency(db, user.id, str(key), digest)
        if existing is not None:
            return Run.model_validate(existing)

        headers = dataset_headers(request, user)
        dataset = await state.dataset.get_dataset(body.dataset_id, headers)
        if dataset is None:
            raise Problem(422, "DATASET_NOT_FOUND")
        if dataset.examples_approved == 0:
            raise Problem(422, "NO_APPROVED_EXAMPLES")
        examples = await state.dataset.list_approved_examples(body.dataset_id, headers, body.sample_size)
        if examples is None:
            raise Problem(422, "DATASET_NOT_FOUND")
        if not examples:
            raise Problem(422, "NO_APPROVED_EXAMPLES")

        run = await create_run(
            db,
            owner_id=user.id,
            key=str(key),
            request_hash=digest,
            dataset_id=body.dataset_id,
            dataset_version=dataset.version,
            baseline_model=body.baseline_model,
            candidate_model=body.candidate_model,
            note=body.note,
            examples=[
                example.model_dump(
                    mode="json", include={"question", "reference_answer", "bad_answer", "source_document"}
                )
                for example in examples
            ],
            trace_id=request.state.trace_id,
            traceparent=request.state.traceparent,
        )
        return Run.model_validate(run)


@router.get(
    "/v1/evaluations/meta",
    operation_id="evaluation.getMeta",
    response_model=EvalMeta,
    responses={401: PROBLEM_RESPONSE},
)
async def meta(user: User):
    return META


@router.get(
    "/v1/evaluations/{runId}",
    operation_id="evaluation.getRun",
    response_model=Run,
    response_model_exclude_none=True,
    responses={401: PROBLEM_RESPONSE, 404: PROBLEM_RESPONSE},
)
async def run_details(runId: str, request: Request, user: User):
    async with request.app.state.sessions() as db:
        return Run.model_validate(await get_run(db, user.id, runId))


@router.post(
    "/v1/evaluations/{runId}:cancel",
    operation_id="evaluation.cancelRun",
    response_model=Run,
    response_model_exclude_none=True,
    responses={401: PROBLEM_RESPONSE, 404: PROBLEM_RESPONSE, 409: PROBLEM_RESPONSE},
)
async def cancel(runId: str, request: Request, user: User):
    async with request.app.state.sessions() as db, db.begin():
        return Run.model_validate(await cancel_run(db, user.id, runId))


@router.get(
    "/v1/evaluations/{runId}/results",
    operation_id="evaluation.listResults",
    response_model=ResultPage,
    response_model_exclude_none=True,
    responses={401: PROBLEM_RESPONSE, 404: PROBLEM_RESPONSE, 422: PROBLEM_RESPONSE},
)
async def results(
    runId: str,
    request: Request,
    user: User,
    verdict: Verdict | None = None,
    limit: Limit = 50,
    cursor: str | None = None,
):
    async with request.app.state.sessions() as db:
        rows, next_cursor = await list_results(db, user.id, runId, verdict, limit, cursor)
        return ResultPage(items=[ResultCase.model_validate(row) for row in rows], next_cursor=next_cursor)


@router.get(
    "/v1/evaluations/{runId}/events",
    operation_id="evaluation.streamRun",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}},
        401: PROBLEM_RESPONSE,
        404: PROBLEM_RESPONSE,
    },
)
async def events(runId: str, request: Request, user: User):
    state = request.app.state
    async with state.sessions() as db:
        run = Run.model_validate(await get_run(db, user.id, runId))
    return StreamingResponse(
        stream_events(state.sessions, user.id, run, state.settings.sse_poll_interval),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
