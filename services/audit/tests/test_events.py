import json
from datetime import UTC, datetime

import pytest

from app.domain.events import MAPPING, AuditEvent, map_event, sanitize
from app.events.retry import RetryStore


def envelope(kind="documents.deleted.v1", **data):
    return {
        "specversion": "1.0",
        "id": "event-1",
        "source": kind.split(".")[0],
        "type": kind,
        "time": "2026-12-01T10:00:00Z",
        "datacontenttype": "application/json",
        "data": {"document_id": "doc-1", "space_id": "space-1", **data},
    }


@pytest.mark.parametrize("kind,action", MAPPING.items())
def test_mapping(kind, action):
    event = map_event(envelope(kind))
    assert event.event_id == "event-1"
    assert event.action == action
    assert event.outcome == ("failure" if kind == "ingest.failed.v1" else "success")


@pytest.mark.parametrize(
    "data,outcome",
    [
        ({"finish_reason": "error"}, "failure"),
        ({"status": "failed"}, "failure"),
        ({"outcome": "denied"}, "denied"),
        ({}, "success"),
    ],
)
def test_outcome(data, outcome):
    assert map_event(envelope("chat.message.completed.v1", **data)).outcome == outcome


def test_unknown_event_is_audited():
    event = map_event(envelope("documents.future.action.v7"))
    assert event.action == "documents.future.action"


def test_recursive_pii_removal_at_both_ingress_paths():
    details = {
        "content": "private",
        "Text": "private",
        "nested": [{"question": "private", "error": {"message": "private", "code": "TIMEOUT"}}],
        "question_chars": 123,
    }
    event = map_event(envelope(**details))
    direct = AuditEvent(
        event_id="direct", occurred_at=datetime.now(UTC), action="test", outcome="success", details=details
    )
    assert sanitize(details) == {"nested": [{"error": {"code": "TIMEOUT"}}], "question_chars": 123}
    for candidate in (event, direct):
        assert "private" not in candidate.model_dump_json()
        assert candidate.details["question_chars"] == 123


async def test_disk_retry_survives_restart_and_moves_to_dlq(tmp_path):
    store = RetryStore(str(tmp_path / "audit.sqlite3"))
    store.initialize()
    event = map_event(envelope(content="secret"))
    assert await store.enqueue(event, "OperationalError")
    assert not await store.enqueue(event, "OperationalError")
    restarted = RetryStore(store.path)
    assert restarted.depths() == (1, 0)
    with restarted._connect() as db:
        row = dict(db.execute("SELECT * FROM retry").fetchone())
    assert "secret" not in row["event"]
    for attempts in range(1, 5):
        row["attempts"] = attempts
        terminal = restarted.failed(row, "OperationalError")
    assert terminal
    assert restarted.depths() == (0, 1)


async def test_database_failure_queues_without_stopping_consumer(tmp_path):
    from app.config import Settings
    from app.events.worker import EventWorker

    store = RetryStore(str(tmp_path / "audit.sqlite3"))
    store.initialize()
    worker = EventWorker(Settings(), None, store)

    async def broken(event):
        raise ConnectionError("database is offline")

    worker.write = broken
    assert await worker.accept(map_event(envelope(question="secret")))
    assert store.depths() == (1, 0)


async def test_unknown_bus_event_is_acknowledged(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.config import Settings
    from app.events.worker import EventWorker

    worker = EventWorker(Settings(), None, RetryStore(str(tmp_path / "retry.sqlite3")))
    worker.accept = AsyncMock(return_value=True)
    message = SimpleNamespace(data=json.dumps(envelope("documents.future.v2")).encode(), ack=AsyncMock())
    await worker.handle(message)
    message.ack.assert_awaited_once()
