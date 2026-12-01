"""Приёмка chat: сессии, SSE-поток, цитаты, честный отказ.

Критерии — docs/briefs/07-chat.md. Требует запущенных retrieval и models:
чат оркестрирует их, поэтому тесты гоняются на живом стенде (см. scripts/e2e_g3.py).
"""

import json
import uuid

import pytest

from conftest import mint_act_token

pytestmark = pytest.mark.chat


def _client(api):
    client = api("acc-admin:admin:hr,finance")
    token = mint_act_token(spaces=("hr", "finance"))
    if token:
        client.headers["X-Act-Token"] = token
    return client


def _events(response) -> list[tuple[str, dict]]:
    """Разбирает SSE-поток в список (event, data)."""
    events: list[tuple[str, dict]] = []
    name = None
    for line in response.iter_lines():
        if not line:
            name = None
            continue
        if line.startswith("event:"):
            name = line[len("event:"):].strip()
        elif line.startswith("data:") and name:
            payload = line[len("data:"):].strip()
            try:
                events.append((name, json.loads(payload)))
            except json.JSONDecodeError:
                events.append((name, {"raw": payload}))
    return events


def test_healthz(anon) -> None:
    assert anon.get("/healthz").status_code == 200


def test_create_session(api) -> None:
    client = _client(api)
    response = client.post("/v1/sessions", json={"title": "G3", "space_ids": ["hr"]})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["id"]
    assert body["user_id"]
    assert body["message_count"] == 0


def test_foreign_session_is_hidden(api) -> None:
    client = _client(api)
    assert client.get(f"/v1/sessions/{uuid.uuid4().hex}").status_code == 404


def test_send_message_streams_with_citations(api) -> None:
    client = _client(api)
    session = client.post("/v1/sessions", json={"title": "вопрос", "space_ids": ["hr"]})
    session_id = session.json()["id"]

    with client.stream(
        "POST",
        f"/v1/sessions/{session_id}/messages",
        json={"content": "Какой порядок предоставления отпуска без сохранения зарплаты?"},
    ) as response:
        assert response.status_code == 200, response.read().decode(errors="replace")
        events = _events(response)

    names = [name for name, _ in events]
    assert names[0] == "meta", names[:5]
    assert "retrieval" in names
    assert names[-1] == "done", names[-5:]
    assert "delta" in names, "нет ни одного токена ответа"

    citations = [data for name, data in events if name == "citation"]
    assert citations, "ответ без цитат недопустим"
    for citation in citations:
        assert citation["anchor"].startswith("#chunk-")
        assert citation["document_id"]
        assert citation["index"] >= 1


def test_no_answer_without_context(api) -> None:
    client = _client(api)
    session = client.post("/v1/sessions", json={"title": "пусто", "space_ids": ["hr"]})
    session_id = session.json()["id"]

    with client.stream(
        "POST",
        f"/v1/sessions/{session_id}/messages",
        json={"content": "квантовый туман на Марсе в 3025 году"},
    ) as response:
        events = _events(response)

    names = [name for name, _ in events]
    assert "no_answer" in names, f"ожидался честный отказ, получено: {names}"
    assert "done" in names
    assert len([n for n in names if n == "delta"]) == 0, "при отказе не должно быть генерации"
