from secrets import compare_digest

from fastapi import APIRouter, Depends, Request, Response

from app.api.schemas import PROBLEM_RESPONSE, ClaimResponse, FinishRequest, Job, ProgressRequest
from app.domain import worker
from app.domain.errors import Problem

WORKER_AUTH_HEADER = "X-Worker-Token"
WORKER_TOKEN_PARAMETER = {
    "parameters": [{
        "name": WORKER_AUTH_HEADER,
        "in": "header",
        "required": True,
        "description": "Сервисный токен воркера (env WORKER_TOKEN)",
        "schema": {"type": "string"},
    }],
}


async def authenticate_worker(request: Request) -> None:
    settings = request.app.state.settings
    token = request.headers.get(WORKER_AUTH_HEADER, "")
    if not compare_digest(token.encode(), settings.worker_token.encode()):
        raise Problem(401, "INVALID_WORKER_TOKEN")
    if settings.trainer_mode != "worker":
        raise Problem(409, "WORKER_MODE_DISABLED")


router = APIRouter(
    prefix="/internal/v1/training",
    tags=["internal"],
    dependencies=[Depends(authenticate_worker)],
    responses={401: PROBLEM_RESPONSE, 409: PROBLEM_RESPONSE},
)


@router.post(
    "/claim",
    operation_id="training.claimJob",
    response_model=ClaimResponse,
    response_model_exclude_none=True,
    responses={204: {"description": "Очередь пуста"}},
    openapi_extra=WORKER_TOKEN_PARAMETER,
)
async def claim(request: Request):
    async with request.app.state.sessions() as db, db.begin():
        job = await worker.claim_job(db)
        if job is None:
            return Response(status_code=204)
        return ClaimResponse.model_validate({"job": job, "examples": job.examples})


@router.post(
    "/jobs/{jobId}:progress",
    operation_id="training.reportProgress",
    response_model=Job,
    response_model_exclude_none=True,
    responses={404: PROBLEM_RESPONSE, 422: PROBLEM_RESPONSE},
    openapi_extra=WORKER_TOKEN_PARAMETER,
)
async def progress(jobId: str, body: ProgressRequest, request: Request):
    fields = body.model_dump(exclude_unset=True)
    message = fields.pop("message", None)
    async with request.app.state.sessions() as db, db.begin():
        job = await worker.report_progress(db, jobId, fields, message)
        return Job.model_validate(job)


@router.post(
    "/jobs/{jobId}:finish",
    operation_id="training.finishJob",
    response_model=Job,
    response_model_exclude_none=True,
    responses={404: PROBLEM_RESPONSE, 422: PROBLEM_RESPONSE},
    openapi_extra=WORKER_TOKEN_PARAMETER,
)
async def finish(jobId: str, body: FinishRequest, request: Request):
    async with request.app.state.sessions() as db, db.begin():
        job = await worker.finish_job(db, jobId, **body.model_dump(exclude_unset=True))
        return Job.model_validate(job)
