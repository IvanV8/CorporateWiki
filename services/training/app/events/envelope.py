from datetime import datetime
from secrets import token_bytes

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Job, Outbox, now

STARTED = "training.job.started.v1"
COMPLETED = "training.job.completed.v1"
FAILED = "training.job.failed.v1"
SUBJECTS = (STARTED, COMPLETED, FAILED)


def event_id(at: datetime) -> str:
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    milliseconds = int(at.timestamp() * 1000)
    value = (milliseconds << 80) | int.from_bytes(token_bytes(10), "big")
    return "".join(alphabet[(value >> shift) & 31] for shift in range(125, -1, -5))


def enqueue_event(db: AsyncSession, job: Job, event_type: str) -> None:
    at = now()
    identifier = event_id(at)
    data = {
        "job_id": job.id,
        "status": job.status,
        "dataset_id": job.dataset_id,
        "dataset_version": job.dataset_version,
        "base_model": job.base_model,
        "method": job.method,
        "examples_used": job.examples_used,
        "created_by": job.created_by,
        "mock": job.mock,
    }
    if job.artifact_uri is not None:
        data["artifact_uri"] = job.artifact_uri
    if job.error is not None:
        data["error"] = job.error
    envelope = {
        "specversion": "1.0",
        "id": identifier,
        "source": "training",
        "type": event_type,
        "time": at.isoformat(),
        "datacontenttype": "application/json",
        "subject": f"job/{job.id}",
        "data": data,
    }
    if job.traceparent:
        envelope["traceparent"] = job.traceparent
    db.add(Outbox(id=identifier, event=envelope, created_at=at, next_attempt_at=at))
