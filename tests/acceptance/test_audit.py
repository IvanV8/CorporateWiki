"""Приёмка audit: журнал, дедупликация, PII, экспорт.

Критерии — docs/briefs/08-audit.md.
"""

import uuid

import pytest

from conftest import mint_act_token

pytestmark = pytest.mark.audit


def _admin(api):
    client = api("acc-admin:admin:hr,finance")
    token = mint_act_token(spaces=("hr", "finance"))
    if token:
        client.headers["X-Act-Token"] = token
    return client


def test_healthz(anon) -> None:
    assert anon.get("/healthz").status_code == 200


def test_requires_admin(anon) -> None:
    response = anon.get("/v1/events")
    assert response.status_code in (401, 403), response.text


def test_event_is_stored_and_visible(api) -> None:
    client = _admin(api)
    event_id = f"evt-{uuid.uuid4().hex[:12]}"
    payload = {
        "events": [
            {
                "event_id": event_id,
                "occurred_at": "2026-12-01T10:00:00Z",
                "source": "documents",
                "action": "document.deleted",
                "entity_type": "document",
                "entity_id": "doc-1",
                "actor": {"type": "user", "id": "u-1"},
                "outcome": "success",
                "request_id": "req-1",
                "details": {"space_id": "hr"},
            }
        ]
    }
    created = client.post("/internal/v1/events", json=payload)
    assert created.status_code in (200, 201, 202), created.text

    fetched = client.get(f"/v1/events/{event_id}")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["event_id"] == event_id


def test_duplicate_event_is_ignored(api) -> None:
    client = _admin(api)
    event_id = f"evt-{uuid.uuid4().hex[:12]}"
    event = {
        "event_id": event_id,
        "occurred_at": "2026-12-01T10:05:00Z",
        "source": "ingest",
        "action": "document.indexed",
        "entity_type": "version",
        "entity_id": "v-1",
        "actor": {"type": "service", "id": "ingest"},
        "outcome": "success",
        "details": {"space_id": "hr"},
    }
    for _ in range(2):
        response = client.post("/internal/v1/events", json={"events": [event]})
        assert response.status_code in (200, 201, 202), response.text

    listed = client.get("/v1/events", params={"entity_id": "v-1", "limit": 50})
    matching = [item for item in listed.json()["items"] if item["event_id"] == event_id]
    assert len(matching) == 1, "повторная доставка не должна дублировать запись"


def test_pii_is_stripped(api) -> None:
    client = _admin(api)
    event_id = f"evt-{uuid.uuid4().hex[:12]}"
    payload = {
        "events": [
            {
                "event_id": event_id,
                "occurred_at": "2026-12-01T10:10:00Z",
                "source": "chat",
                "action": "chat.answered",
                "entity_type": "session",
                "entity_id": "s-1",
                "actor": {"type": "user", "id": "u-1"},
                "outcome": "success",
                "details": {"space_id": "hr", "content": "секретный текст", "text": "ещё текст", "safe": "ok"},
            }
        ]
    }
    response = client.post("/internal/v1/events", json=payload)
    assert response.status_code in (200, 201, 202), response.text

    fetched = client.get(f"/v1/events/{event_id}")
    assert fetched.status_code == 200, fetched.text
    details = fetched.json().get("details") or {}
    assert "content" not in details
    assert "text" not in details


def test_export_csv(api) -> None:
    client = _admin(api)
    response = client.get(
        "/v1/events/export",
        params={"from": "2026-01-01T00:00:00Z", "to": "2027-01-01T00:00:00Z"},
    )
    assert response.status_code in (200, 202), response.text
    if response.status_code == 200:
        assert response.headers["content-type"].startswith("text/csv")
