import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError

from app.api.auth import Principal
from app.config import Settings
from app.db.models import events
from app.db.repository import append, query
from app.domain.events import AuditEvent
from app.events.retry import RetryStore
from app.events.worker import EventWorker
from app.main import create_app


@pytest.mark.parametrize("first_delivery", ["http", "bus"])
async def test_ingress_preserves_event_id_and_deduplicates_across_channels(
    sessions, tmp_path, first_delivery
):
    event_id = "evt-abc123-" + str(uuid4())
    space = str(uuid4())
    body = {
        "event_id": event_id,
        "occurred_at": "2026-12-01T10:00:00Z",
        "action": "document.deleted",
        "entity_type": "document",
        "entity_id": "doc-1",
        "outcome": "success",
        "details": {"space_id": space},
    }
    settings = Settings(auth_dev_mode=True)
    worker = EventWorker(settings, sessions, RetryStore(str(tmp_path / "retry.sqlite3")))
    app = create_app(settings)
    app.state.sessions = sessions
    app.state.worker = worker
    headers = {"X-Dev-User": f"u:admin:{space}"}
    message = SimpleNamespace(
        data=json.dumps(
            {
                "specversion": "1.0",
                "id": event_id,
                "source": "documents",
                "type": "documents.deleted.v1",
                "time": body["occurred_at"],
                "data": {"document_id": "doc-1", "space_id": space},
            }
        ).encode(),
        ack=AsyncMock(),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://audit") as client:
        if first_delivery == "bus":
            await worker.handle(message)
            message.ack.assert_awaited_once()
        else:
            first = await client.post("/internal/v1/events", json={"events": [body]}, headers=headers)
            assert first.status_code == 202
            assert first.json() == {"accepted": 1, "duplicated": 0}
        # Neither replay nor a changed timestamp may create a second journal row.
        for timestamp in (body["occurred_at"], "2027-01-01T10:00:00Z"):
            duplicate = await client.post(
                "/internal/v1/events", json={"events": [{**body, "occurred_at": timestamp}]}, headers=headers
            )
            assert duplicate.status_code == 202
            assert duplicate.json() == {"accepted": 0, "duplicated": 1}
        await worker.handle(message)
        page = await client.get("/v1/events", headers=headers)
        assert page.status_code == 200
        assert [item["event_id"] for item in page.json()["items"]] == [event_id]
        direct = await client.get(f"/v1/events/{event_id}", headers=headers)
        assert direct.status_code == 200
        assert direct.json() == page.json()["items"][0]
    async with sessions() as session:
        assert (
            await session.scalar(
                select(func.count()).select_from(events).where(events.c.event_id == event_id)
            )
            == 1
        )


async def test_deduplication_acl_and_immutable_rows(sessions):
    event_id = str(uuid4())
    space = str(uuid4())
    event = AuditEvent(
        event_id=event_id,
        occurred_at=datetime.now(UTC),
        action="document.deleted",
        outcome="success",
        entity_type="document",
        entity_id=event_id,
        details={"space_id": space},
    )
    async with sessions() as session, session.begin():
        assert await append(session, event)
        assert not await append(session, event)
        # A duplicate with a different timestamp must still be rejected globally.
        assert not await append(session, event.model_copy(update={"occurred_at": datetime.now(UTC)}))
    async with sessions() as session:
        count = await session.scalar(
            select(func.count()).select_from(events).where(events.c.event_id == event_id)
        )
        assert count == 1
        assert (
            await session.execute(
                query(Principal("u", ["admin"], ["other"]), {}).where(events.c.event_id == event_id)
            )
        ).first() is None
    with pytest.raises(DBAPIError):
        async with sessions() as session, session.begin():
            await session.execute(
                update(events).where(events.c.event_id == event_id).values(action="changed")
            )
    with pytest.raises(DBAPIError):
        async with sessions() as session, session.begin():
            await session.execute(text("DELETE FROM events WHERE event_id=:id"), {"id": event_id})
    app = create_app(Settings(auth_dev_mode=True))
    app.state.sessions = sessions
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://audit") as client:
        foreign = {"X-Dev-User": "u:admin:other"}
        assert (await client.get(f"/v1/events/{event_id}", headers=foreign)).status_code == 404
        assert (await client.get(f"/v1/events?entity_id={event_id}", headers=foreign)).json()["items"] == []
        headers = {"X-Dev-User": f"u:admin:{space}"}
        response = await client.get(f"/v1/events/{event_id}", headers=headers)
        assert response.status_code == 200
        export = await client.get(
            "/v1/events/export?from=2000-01-01T00:00:00Z&to=2100-01-01T00:00:00Z", headers=headers
        )
        assert export.status_code == 200
        assert event_id in export.text
