import asyncio
import json
from collections.abc import AsyncIterator
from time import monotonic

from app.api.schemas import Job
from app.db.repository import get_job
from app.domain.jobs import TERMINAL_STATUSES


def sse(event: str, payload: dict) -> str:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return f"event: {event}\ndata: {data}\n\n"


async def stream_events(sessions, owner_id: str, job: Job, poll_interval: float) -> AsyncIterator[str]:
    log_offset = 0
    previous_progress = None
    heartbeat = monotonic() + 15
    replay = job.status in TERMINAL_STATUSES
    while True:
        if not replay and job.progress != previous_progress:
            yield sse("progress", job.progress.model_dump(mode="json"))
            previous_progress = job.progress

        for entry in job.log[log_offset:]:
            yield sse("log", entry.model_dump(mode="json"))
        log_offset = len(job.log)

        if job.status in TERMINAL_STATUSES:
            done = job.model_dump(mode="json", include={"status", "artifact_uri", "error"}, exclude_none=True)
            yield sse("done", done)
            return

        if monotonic() >= heartbeat:
            yield ": keep-alive\n\n"
            heartbeat = monotonic() + 15
        await asyncio.sleep(poll_interval)
        async with sessions() as db:
            job = Job.model_validate(await get_job(db, owner_id, job.id))
