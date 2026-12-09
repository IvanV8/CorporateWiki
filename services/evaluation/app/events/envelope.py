from datetime import datetime
from secrets import token_bytes

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Outbox, Run, now

COMPLETED = "evaluation.run.completed.v1"
FAILED = "evaluation.run.failed.v1"
NATS_SUBJECT_PREFIX = "events."


def event_id(at: datetime) -> str:
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    milliseconds = int(at.timestamp() * 1000)
    value = (milliseconds << 80) | int.from_bytes(token_bytes(10), "big")
    return "".join(alphabet[(value >> shift) & 31] for shift in range(125, -1, -5))


def enqueue_event(db: AsyncSession, run: Run, event_type: str) -> None:
    at = now()
    identifier = event_id(at)
    data = {
        "run_id": run.id,
        "status": run.status,
        "dataset_id": run.dataset_id,
        "dataset_version": run.dataset_version,
        "baseline_model": run.baseline_model,
        "candidate_model": run.candidate_model,
        "metrics": run.metrics,
        "created_by": run.created_by,
        "mock": run.mock,
    }
    if run.error is not None:
        data["error"] = run.error
    envelope = {
        "specversion": "1.0",
        "id": identifier,
        "source": "evaluation",
        "type": event_type,
        "time": at.isoformat(),
        "datacontenttype": "application/json",
        "subject": f"run/{run.id}",
        "data": data,
    }
    if run.traceparent:
        envelope["traceparent"] = run.traceparent
    db.add(Outbox(id=identifier, event=envelope, created_at=at, next_attempt_at=at))
