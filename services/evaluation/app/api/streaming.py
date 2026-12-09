import asyncio
import json
from collections.abc import AsyncIterator
from time import monotonic

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.schemas import ResultCase, Run
from app.db.repository import get_run, list_cases_after
from app.domain.scoring import TERMINAL_STATUSES


def sse(event: str, payload: dict) -> str:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return f"event: {event}\ndata: {data}\n\n"


async def stream_events(
    sessions: async_sessionmaker[AsyncSession], owner_id: str, run: Run, poll_interval: float
) -> AsyncIterator[str]:
    last_position = 0
    previous_progress = None
    heartbeat = monotonic() + 15
    while True:
        completed = run.progress.completed
        if completed > last_position:
            async with sessions() as db:
                # Bound results by this progress snapshot because the next case may already be committed.
                rows = await list_cases_after(db, owner_id, run.id, last_position, completed)
                cases = [ResultCase.model_validate(row) for row in rows]
            for case in cases:
                yield sse("case", case.model_dump(mode="json", exclude_none=True))
            last_position = completed

        progress = {
            "completed": completed,
            "total": run.progress.total,
            "accuracy": run.metrics.accuracy,
            "metrics": run.metrics.model_dump(mode="json", exclude_none=True),
        }
        if progress != previous_progress:
            yield sse("progress", progress)
            previous_progress = progress

        if run.status in TERMINAL_STATUSES:
            yield sse("done", run.model_dump(mode="json", include={"status", "error"}, exclude_none=True))
            return

        if monotonic() >= heartbeat:
            yield ": keep-alive\n\n"
            heartbeat = monotonic() + 15
        await asyncio.sleep(poll_interval)
        async with sessions() as db:
            run = Run.model_validate(await get_run(db, owner_id, run.id))
