import asyncio
from datetime import timedelta

import structlog
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import ResultCase, Run, now
from app.domain.scoring import calculate_metrics, evaluate_case
from app.events.envelope import COMPLETED, FAILED, enqueue_event

log = structlog.get_logger()
RUNNER_LOCK = 0x4556414C55415445
POLL_INTERVAL = 0.1


class EvaluationRunner:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], case_interval: float):
        self.sessions = sessions
        self.case_interval = case_interval

    async def schedule_case(self, db: AsyncSession, run: Run) -> None:
        offset = run.progress["completed"]
        question = await db.scalar(
            select(Run.examples[offset]["question"].as_string()).where(Run.id == run.id)
        )
        run.next_case_at = now() + timedelta(seconds=self.case_interval)
        run.progress = {**run.progress, "current_question": question}

    async def tick(self) -> float:
        async with self.sessions() as db, db.begin():
            # Serialize queue transitions across replicas while keeping sleeps outside transactions.
            locked = await db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": RUNNER_LOCK})
            if not locked:
                return POLL_INTERVAL
            run = await db.scalar(
                select(Run)
                .where(Run.status.in_(("running", "queued")))
                .order_by(Run.status.desc(), Run.created_at, Run.id)
                .limit(1)
                .with_for_update()
            )
            if run is None:
                return POLL_INTERVAL
            if run.status == "queued":
                run.status = "running"
                run.started_at = now()
                await self.schedule_case(db, run)
            elif run.next_case_at <= now():
                await self.advance(db, run)
            if run.next_case_at is None:
                return 0
            delay = (run.next_case_at - now()).total_seconds()
            return min(POLL_INTERVAL, max(0, delay))

    async def advance(self, db: AsyncSession, run: Run) -> None:
        completed = run.progress["completed"] + 1
        example = await db.scalar(select(Run.examples[completed - 1]).where(Run.id == run.id))
        question = example["question"]
        expected = example["reference_answer"]
        source_document = example.get("source_document") or None
        try:
            score = evaluate_case(
                question, expected, example.get("bad_answer"), source_document,
                run.baseline_model, run.candidate_model,
            )
        except Exception:
            log.exception("evaluation_run_failed", run_id=run.id, trace_id=run.trace_id)
            run.error = "Mock evaluation failed"
            self.finish(db, run, "failed", FAILED)
            return

        db.add(
            ResultCase(
                run_id=run.id,
                position=completed,
                question=question,
                expected=expected,
                source_document=source_document,
                baseline_answer=score.baseline_answer,
                candidate_answer=score.candidate_answer,
                baseline_ok=score.baseline_ok,
                candidate_ok=score.candidate_ok,
                verdict=score.verdict,
            )
        )
        await db.flush()
        source_present = ResultCase.source_document.is_not(None)
        counts = await db.execute(
            select(
                func.count().filter(ResultCase.baseline_ok),
                func.count().filter(ResultCase.candidate_ok),
                func.count().filter(source_present),
                func.count().filter(source_present, ResultCase.baseline_ok),
                func.count().filter(source_present, ResultCase.candidate_ok),
            ).where(ResultCase.run_id == run.id)
        )
        run.metrics = calculate_metrics(completed, *counts.one())
        run.progress = {**run.progress, "completed": completed}
        if completed == run.progress["total"]:
            self.finish(db, run, "succeeded", COMPLETED)
        else:
            await self.schedule_case(db, run)

    @staticmethod
    def finish(db: AsyncSession, run: Run, status: str, event_type: str) -> None:
        run.status = status
        run.finished_at = now()
        run.next_case_at = None
        run.progress = {**run.progress, "current_question": None}
        enqueue_event(db, run, event_type)

    async def run(self) -> None:
        while True:
            try:
                delay = await self.tick()
            except Exception:
                log.exception("evaluation_runner_failed")
                delay = POLL_INTERVAL
            await asyncio.sleep(delay)
