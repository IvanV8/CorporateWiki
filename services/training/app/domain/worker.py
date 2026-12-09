from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.db.models import Job, append_log, now
from app.domain.errors import Problem
from app.events.envelope import COMPLETED, FAILED, STARTED, enqueue_event


async def claim_job(db: AsyncSession) -> Job | None:
    job = await db.scalar(
        select(Job)
        .options(undefer(Job.examples))
        .where(Job.status == "queued")
        .order_by(Job.created_at, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if job is not None:
        job.status = "running"
        job.started_at = now()
        job.mock = False
        append_log(job, "info", "Воркер начал дообучение")
        enqueue_event(db, job, STARTED)
    return job


async def _lock_job(db: AsyncSession, job_id: str) -> Job:
    job = None if "\x00" in job_id else await db.get(Job, job_id, with_for_update=True)
    if job is None:
        raise Problem(404, "JOB_NOT_FOUND")
    return job


async def report_progress(db: AsyncSession, job_id: str, progress: dict, message: str | None) -> Job:
    job = await _lock_job(db, job_id)
    if job.status != "running":
        raise Problem(409, "JOB_NOT_RUNNING")
    job.progress = {**job.progress, **progress}
    if message is not None:
        append_log(job, "info", message)
    return job


async def finish_job(
    db: AsyncSession,
    job_id: str,
    *,
    status: Literal["succeeded", "failed"],
    artifact_uri: str | None = None,
    error: str | None = None,
    examples_trained: int | None = None,
) -> Job:
    job = await _lock_job(db, job_id)
    if job.status == "cancelled":
        raise Problem(409, "JOB_CANCELLED")
    if job.status != "running":
        raise Problem(409, "JOB_NOT_RUNNING")
    job.status = status
    job.finished_at = now()
    job.artifact_uri = artifact_uri
    job.error = error
    if examples_trained is not None:
        job.examples_used = examples_trained
    if status == "succeeded":
        append_log(job, "info", "Воркер завершил дообучение")
        enqueue_event(db, job, COMPLETED)
    else:
        append_log(job, "error", error or "Дообучение завершилось ошибкой")
        enqueue_event(db, job, FAILED)
    return job
