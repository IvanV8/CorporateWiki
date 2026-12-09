import asyncio
from random import uniform

import structlog
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Job, append_log, now
from app.events.envelope import COMPLETED, FAILED, STARTED, enqueue_event

log = structlog.get_logger()
TRAINER_LOCK = 0x747261696E696E67


class Trainer:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        step_interval: float,
        gpu_memory_gb: float,
    ):
        self.sessions = sessions
        self.step_interval = step_interval
        self.gpu_memory_gb = gpu_memory_gb

    def progress_for_step(self, job: Job) -> dict:
        step = job.progress["step"] + 1
        total = job.progress["total_steps"]
        loss_drop = 2.1 / max(1, total - 1)
        noise = min(0.03, loss_drop / 3)
        loss = 2.5 - loss_drop * (step - 1) + uniform(-noise, noise)  # noqa: S311
        memory = 9.13 if job.method == "qlora" else 15.66
        return {
            "step": step,
            "total_steps": total,
            "epoch": step * job.hyperparams["epochs"] / total,
            "loss": round(loss, 6),
            "val_loss": round(loss + 0.1, 6) if step % 10 == 0 else None,
            "gpu_mem_gb": min(memory, self.gpu_memory_gb),
        }

    async def claim(self, db: AsyncSession) -> tuple[str, str] | None:
        async with db.begin():
            job = await db.scalar(
                select(Job)
                .where(Job.mock.is_(True), Job.status.in_(("queued", "running")))
                .order_by((Job.status == "running").desc(), Job.created_at, Job.id)
                .limit(1)
                .with_for_update()
            )
            if job is None:
                return None
            if job.status == "queued":
                job.status = "running"
                job.started_at = now()
                append_log(job, "info", "Начато пробное дообучение")
                enqueue_event(db, job, STARTED)
            return job.id, job.trace_id

    async def advance(self, db: AsyncSession, job_id: str) -> bool:
        async with db.begin():
            job = await db.get(Job, job_id, with_for_update=True, populate_existing=True)
            if job is None or job.status != "running":
                return False
            job.progress = self.progress_for_step(job)
            step = job.progress["step"]
            if step % 10 == 0:
                append_log(job, "info", f"контрольная точка сохранена (шаг {step})")
            if step < job.progress["total_steps"]:
                return True
            job.status = "succeeded"
            job.finished_at = now()
            job.artifact_uri = f"s3://training/{job.id}/adapter"
            append_log(job, "info", "Пробное дообучение завершено")
            enqueue_event(db, job, COMPLETED)
            return False

    async def fail(self, db: AsyncSession, job_id: str, error: Exception) -> None:
        async with db.begin():
            job = await db.get(Job, job_id, with_for_update=True, populate_existing=True)
            if job is None or job.status != "running":
                return
            job.status = "failed"
            job.error = str(error) or type(error).__name__
            job.finished_at = now()
            append_log(job, "error", job.error)
            enqueue_event(db, job, FAILED)

    async def train(self, db: AsyncSession, job_id: str, trace_id: str) -> None:
        try:
            while True:
                await asyncio.sleep(self.step_interval)
                if not await self.advance(db, job_id):
                    return
        except SQLAlchemyError:
            raise
        except Exception as exc:
            log.exception("training_job_failed", job_id=job_id, trace_id=trace_id)
            await self.fail(db, job_id, exc)

    async def run(self) -> None:
        engine = self.sessions.kw["bind"]
        lock_params = {"key": TRAINER_LOCK}
        while True:
            try:
                async with engine.connect() as connection:
                    try:
                        locked = await connection.scalar(
                            text("SELECT pg_try_advisory_lock(:key)"), lock_params
                        )
                    except asyncio.CancelledError:
                        await connection.invalidate()
                        raise
                    if locked:
                        try:
                            await connection.commit()
                            # All writes use the connection holding the session lock. Its loss also
                            # stops the old worker from writing before another replica resumes the job.
                            async with self.sessions(bind=connection) as db:
                                claimed = await self.claim(db)
                                if claimed:
                                    await self.train(db, *claimed)
                        finally:
                            if not connection.invalidated:
                                try:
                                    await connection.execute(
                                        text("SELECT pg_advisory_unlock(:key)"), lock_params
                                    )
                                    await connection.commit()
                                except BaseException:
                                    await connection.invalidate()
                                    raise
                        if claimed:
                            continue
            except Exception:
                log.exception("training_worker_failed")
            await asyncio.sleep(0.1)
