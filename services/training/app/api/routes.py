import hashlib
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse

from app.api.auth import Principal, authenticate
from app.api.schemas import CreateJobRequest, Job, JobPage, ProblemResponse, TrainingMeta
from app.api.streaming import stream_events
from app.db.models import append_log, now
from app.db.repository import create_job, get_job, idempotency, list_jobs
from app.domain.errors import Problem
from app.domain.jobs import TERMINAL_STATUSES, Status, precision_warning, total_steps

router = APIRouter(tags=["training"])
User = Annotated[Principal, Depends(authenticate)]
Key = Annotated[UUID, Header(alias="Idempotency-Key")]
Limit = Annotated[int, Query(ge=1, le=100)]
PROBLEM_RESPONSE = {
    "description": "Ошибка RFC 7807",
    "content": {"application/problem+json": {"schema": ProblemResponse.model_json_schema()}},
}

BASE_MODELS = [
    {"id": f"Qwen/Qwen2.5-{size}-Instruct", "label": f"Qwen2.5 {size} Instruct",
     "params_b": params, "recommended_method": method}
    for size, params, method in [("0.5B", 0.5, "lora"), ("7B", 7, "qlora"), ("14B", 14, "qlora")]
]
METHODS = [
    {"id": "sft", "label": "SFT", "description": "Дообучение всех параметров на размеченных примерах."},
    {"id": "lora", "label": "LoRA", "description": "Дообучение адаптеров поверх базовой модели в fp16."},
    {"id": "qlora", "label": "QLoRA", "description": "Дообучение адаптеров с 4-bit (NF4) квантизацией."},
]


@router.get(
    "/v1/training/jobs",
    operation_id="training.listJobs",
    response_model=JobPage,
    response_model_exclude_none=True,
    responses={422: PROBLEM_RESPONSE},
)
async def jobs(request: Request, user: User, status: Status | None = None,
               limit: Limit = 20, cursor: str | None = None):
    async with request.app.state.sessions() as db:
        rows, next_cursor = await list_jobs(db, user.id, status, limit, cursor)
        return JobPage(items=[Job.model_validate(row) for row in rows], next_cursor=next_cursor)


@router.post(
    "/v1/training/jobs",
    operation_id="training.createJob",
    status_code=201,
    response_model=Job,
    response_model_exclude_none=True,
    responses={422: PROBLEM_RESPONSE},
)
async def enqueue(body: CreateJobRequest, request: Request, user: User, key: Key):
    state = request.app.state
    trace_id = request.state.trace_id
    digest = hashlib.sha256(body.model_dump_json().encode()).hexdigest()

    async with state.sessions() as db, db.begin():
        existing = await idempotency(db, user.id, str(key), digest)
        if existing is not None:
            return Job.model_validate(existing)

        headers = {"X-Trace-Id": trace_id}
        if user.act_token:
            headers["X-Act-Token"] = user.act_token
        elif state.settings.auth_dev_mode:
            headers["X-Dev-User"] = request.headers["X-Dev-User"]
        if request.state.traceparent:
            headers["traceparent"] = request.state.traceparent
        dataset = await state.dataset.get_dataset(body.dataset_id, headers)
        if dataset is None:
            raise Problem(422, "DATASET_NOT_FOUND")
        if dataset.examples_approved == 0:
            raise Problem(422, "NO_APPROVED_EXAMPLES")

        job = await create_job(
            db, owner_id=user.id, key=str(key), request_hash=digest, body=body,
            dataset_version=dataset.version, examples_used=dataset.examples_approved,
            total_steps=total_steps(dataset.examples_approved, body.hyperparams.batch_size,
                                    body.hyperparams.epochs),
            trace_id=trace_id, traceparent=request.state.traceparent,
        )
        append_log(job, "warn", precision_warning(body.method))
        return Job.model_validate(job)


@router.get(
    "/v1/training/jobs/{jobId}",
    operation_id="training.getJob",
    response_model=Job,
    response_model_exclude_none=True,
    responses={404: PROBLEM_RESPONSE},
)
async def job_details(jobId: str, request: Request, user: User):
    async with request.app.state.sessions() as db:
        return Job.model_validate(await get_job(db, user.id, jobId))


@router.post(
    "/v1/training/jobs/{jobId}:cancel",
    operation_id="training.cancelJob",
    response_model=Job,
    response_model_exclude_none=True,
    responses={409: PROBLEM_RESPONSE},
)
async def cancel_job(jobId: str, request: Request, user: User):
    async with request.app.state.sessions() as db, db.begin():
        job = await get_job(db, user.id, jobId, lock=True)
        if job.status in TERMINAL_STATUSES:
            raise Problem(409, "JOB_NOT_CANCELLABLE")
        job.status = "cancelled"
        job.finished_at = now()
        append_log(job, "info", "Задание отменено.")
        return Job.model_validate(job)


@router.get(
    "/v1/training/jobs/{jobId}/events",
    operation_id="training.streamJob",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}},
        404: PROBLEM_RESPONSE,
    },
)
async def job_events(jobId: str, request: Request, user: User):
    state = request.app.state
    async with state.sessions() as db:
        job = Job.model_validate(await get_job(db, user.id, jobId))
    return StreamingResponse(
        stream_events(state.sessions, user.id, job, state.settings.sse_poll_interval),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/v1/training/meta", operation_id="training.getMeta", response_model=TrainingMeta)
async def meta(request: Request, user: User):
    settings = request.app.state.settings
    return {
        "base_models": BASE_MODELS,
        "methods": METHODS,
        "gpu": {
            "name": settings.gpu_name,
            "memory_gb": settings.gpu_memory_gb,
            "available": settings.gpu_memory_gb > 0,
        },
    }
