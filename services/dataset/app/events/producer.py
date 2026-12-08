from hashlib import sha256
from secrets import randbits, token_hex
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Example, OutboxEvent

REVIEW_EVENT_TYPES = {
    "approved": "dataset.example.approved.v1",
    "rejected": "dataset.example.rejected.v1",
}
_ULID_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def event_subject(event_type: str) -> str:
    return f"events.{event_type}"


def _traceparent(trace_id: str) -> str:
    try:
        trace_hex = UUID(trace_id).hex
    except ValueError:
        trace_hex = sha256(trace_id.encode()).hexdigest()[:32]
    if trace_hex == "0" * 32:
        trace_hex = sha256(trace_id.encode()).hexdigest()[:32]
    span_id = token_hex(8)
    return f"00-{trace_hex}-{span_id}-01"


def record_review_event(session: AsyncSession, example: Example, trace_id: str) -> None:
    event_type = REVIEW_EVENT_TYPES[example.status]
    occurred_at = example.reviewed_at
    if occurred_at is None or example.reviewed_by is None:
        raise ValueError("An example review must include its reviewer and timestamp")

    # Store the 128 ULID bits in PostgreSQL's native UUID column.
    event_bits = (int(occurred_at.timestamp() * 1000) << 80) | randbits(80)
    event_id = "".join(_ULID_ALPHABET[(event_bits >> shift) & 31] for shift in range(125, -1, -5))
    timestamp = occurred_at.isoformat()
    payload = {
        "specversion": "1.0",
        "id": event_id,
        "source": "dataset",
        "type": event_type,
        "subject": f"example/{example.id}",
        "time": timestamp,
        "datacontenttype": "application/json",
        "traceparent": _traceparent(trace_id),
        "data": {
            "example_id": str(example.id),
            "dataset_id": str(example.dataset_id),
            "status": example.status,
            "reviewed_by": example.reviewed_by,
            "reviewed_at": timestamp,
            "actor": {"type": "user", "id": example.reviewed_by},
            "occurred_at": timestamp,
            "correlation_id": trace_id,
        },
    }
    session.add(
        OutboxEvent(
            id=UUID(int=event_bits),
            event_type=event_type,
            payload=payload,
            created_at=occurred_at,
            available_at=occurred_at,
            attempts=0,
        )
    )
