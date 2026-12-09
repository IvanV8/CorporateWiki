from datetime import datetime
from secrets import token_bytes

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Deployment, ModelVersion, Outbox, now

REGISTERED = "registry.model.registered.v1"
DEPLOYED = "registry.model.deployed.v1"
ROLLED_BACK = "registry.model.rolled_back.v1"
NATS_SUBJECT_PREFIX = "events."


def event_id(at: datetime) -> str:
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    milliseconds = int(at.timestamp() * 1000)
    value = (milliseconds << 80) | int.from_bytes(token_bytes(10), "big")
    return "".join(alphabet[(value >> shift) & 31] for shift in range(125, -1, -5))


def enqueue_event(
    db: AsyncSession,
    model: ModelVersion,
    event_type: str,
    *,
    deployment: Deployment | None = None,
    traceparent: str | None = None,
) -> None:
    at = now()
    identifier = event_id(at)
    data = {
        "model_version_id": model.id,
        "alias": model.alias,
        "kind": model.kind,
        "base_model": model.base_model,
        "version": int(model.version),
        "status": model.status,
        "artifact_uri": model.artifact_uri,
        "dataset_id": model.dataset_id,
        "evaluation_id": model.evaluation_id,
        "metrics": model.metrics,
        "created_by": model.created_by,
    }
    if deployment is not None:
        data.update(
            deployment_id=deployment.id,
            action=deployment.action,
            previous_version_id=deployment.previous_version_id,
            actor=deployment.actor,
            deployed_at=deployment.created_at.isoformat(),
        )
    envelope = {
        "specversion": "1.0",
        "id": identifier,
        "source": "registry",
        "type": event_type,
        "time": at.isoformat(),
        "datacontenttype": "application/json",
        "subject": f"model/{model.id}",
        "data": data,
    }
    if traceparent:
        envelope["traceparent"] = traceparent
    db.add(Outbox(id=identifier, event=envelope, created_at=at, next_attempt_at=at))
