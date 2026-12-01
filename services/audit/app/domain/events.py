from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field, field_validator

EntityType = Literal["document", "version", "user", "space", "session", "job", "policy"]
Outcome = Literal["success", "denied", "failure"]
FORBIDDEN = frozenset({"content", "text", "question", "message"})


def sanitize(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: sanitize(v) for k, v in value.items() if k.casefold() not in FORBIDDEN}
    if isinstance(value, list):
        return [sanitize(v) for v in value]
    return value


class Actor(BaseModel):
    type: Literal["user", "service", "system"]
    id: str
    display_name: str | None = None


class AuditEvent(BaseModel):
    event_id: str
    occurred_at: AwareDatetime
    source: str | None = None
    action: str
    entity_type: EntityType | None = None
    entity_id: str | None = None
    actor: Actor | None = None
    outcome: Outcome
    request_id: str | None = None
    trace_id: str | None = None
    ip: str | None = None
    user_agent: str | None = None
    correlation_id: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)

    @field_validator("details", mode="before")
    @classmethod
    def clean_details(cls, value):
        return sanitize(value)


class Batch(BaseModel):
    events: list[AuditEvent] = Field(max_length=500)


class AuditEventPage(BaseModel):
    items: list[AuditEvent]
    next_cursor: str | None = None


class IngestResult(BaseModel):
    accepted: int
    duplicated: int


MAPPING = {
    "documents.version.created.v1": "document.uploaded",
    "documents.metadata.updated.v1": "document.metadata.updated",
    "documents.deleted.v1": "document.deleted",
    "ingest.stage.changed.v1": "ingest.stage.changed",
    "ingest.completed.v1": "document.indexed",
    "ingest.failed.v1": "ingest.failed",
    "chat.message.completed.v1": "chat.answered",
    "access.policy.changed.v1": "policy.changed",
    "models.usage.recorded.v1": "models.usage.recorded",
}


def map_event(envelope: dict) -> AuditEvent:
    if envelope.get("specversion") != "1.0" or not isinstance(envelope.get("data"), dict):
        raise ValueError("Invalid CloudEvent")
    data = envelope["data"]
    kind = envelope["type"].removeprefix("events.")
    action = MAPPING.get(kind, kind.rsplit(".v", 1)[0])
    outcome = "success"
    if data.get("outcome") == "denied" or data.get("status") == "denied" or ".denied" in kind:
        outcome = "denied"
    elif (
        data.get("outcome") == "failure"
        or data.get("status") == "failed"
        or data.get("finish_reason") == "error"
        or ".failed" in kind
    ):
        outcome = "failure"
    entity_type = entity_id = None
    keys = [("session", "session_id"), ("job", "job_id"), ("space", "space_id"), ("user", "user_id")]
    if action.startswith("document."):
        keys.insert(0, ("document", "document_id"))
    if action == "policy.changed":
        entity_type, entity_id = "policy", data.get("space_id", data.get("subject_id"))
    else:
        for candidate, key in keys:
            if key in data:
                entity_type, entity_id = candidate, data[key]
                break
    actor = data.get("actor")
    if actor is None:
        actor = (
            {"type": "user", "id": data["user_id"]}
            if data.get("user_id")
            else {"type": "service", "id": envelope["source"]}
        )
    traceparent = envelope.get("traceparent", "").split("-")
    return AuditEvent(
        event_id=envelope["id"],
        occurred_at=data.get("occurred_at", envelope["time"]),
        source=envelope["source"],
        action=action,
        outcome=outcome,
        entity_type=entity_type,
        entity_id=entity_id,
        actor=actor,
        request_id=data.get("request_id"),
        correlation_id=data.get("correlation_id"),
        trace_id=traceparent[1] if len(traceparent) == 4 else None,
        details=data,
    )
