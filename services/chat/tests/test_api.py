import json
from pathlib import Path
from uuid import uuid4

import httpx
import jsonschema
import pytest
import yaml
from sqlalchemy import func, select

from app.api.auth import Principal
from app.api.schemas import SendMessageRequest
from app.config import Settings
from app.db.models import Citation, ConsumedEvent, Message, Outbox, Session
from app.domain.orchestrator import answer
from app.events.consumer import consume
from app.main import create_app


def events(response):
    return [
        (block.splitlines()[0][7:], json.loads(block.splitlines()[1][6:]))
        for block in response.text.strip().split("\n\n")
        if block.startswith("event:")
    ]


async def new_session(client, **body):
    response = await client.post("/v1/sessions", json=body, headers={"Idempotency-Key": str(uuid4())})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def contract():
    return yaml.safe_load(
        (Path(__file__).parents[3] / "contracts/openapi/chat-service.yaml").read_text("utf-8")
    )


def validate(value, schema):
    source = contract()
    jsonschema.Draft202012Validator(
        {"$ref": f"#/components/schemas/{schema}", "components": source["components"]}
    ).validate(value)


@pytest.mark.asyncio
async def test_health_operation_ids_and_dev_auth_disabled():
    app = create_app(Settings(auth_dev_mode=False, events_enabled=False))
    expected = {
        op["operationId"]
        for path in contract()["paths"].values()
        for method, op in path.items()
        if method in {"get", "post", "delete"}
    }
    published = {
        op.get("operationId")
        for path in app.openapi()["paths"].values()
        for method, op in path.items()
        if method in {"get", "post", "delete"}
    }
    assert expected <= published
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/metrics")).status_code == 200
        response = await client.get("/v1/sessions", headers={"X-Dev-User": "alice:admin:hr"})
        assert response.status_code == 401
        assert response.headers["content-type"].startswith("application/problem+json")
        validate(response.json(), "Problem")


@pytest.mark.asyncio
async def test_stream_contract_idempotency_history_feedback(api, sessions):
    client, app = api
    session_id = await new_session(client, title="Leave", space_ids=["hr"])
    path = f"/v1/sessions/{session_id}/messages"
    key = {"Idempotency-Key": str(uuid4())}
    response = await client.post(path, json={"content": "How many days?"}, headers=key)
    stream = events(response)
    names = [name for name, _ in stream]
    assert names[0:2] == ["meta", "retrieval"]
    assert names[-3:] == ["citation", "usage", "done"]
    assert all(name == "delta" for name in names[2:-3])
    content = "".join(data["text"] for name, data in stream if name == "delta")
    assert "[99]" not in content and "[1]" in content
    assert app.state.retrieval.calls[0][1]["X-Act-Token"] == "forward-this"
    assert app.state.retrieval.calls[0][1]["X-Dev-User"] == "alice:user:hr"
    validate((await client.get(f"/v1/sessions/{session_id}")).json(), "Session")
    history = (await client.get(path)).json()
    validate(history, "MessagePage")
    assert len(history["items"]) == 2
    assert (await client.post(path, json={"content": "How many days?"}, headers=key)).status_code == 200
    assert len(app.state.models.calls) == 1
    assert (await client.post(path, json={"content": "different"}, headers=key)).status_code == 409
    message_id = stream[0][1]["message_id"]
    feedback = f"/v1/messages/{message_id}/feedback"
    assert (await client.post(feedback, json={"rating": "up"})).status_code == 204
    assert (await client.post(feedback, json={"rating": "wrong"})).status_code == 422
    async with sessions() as db:
        event = await db.scalar(select(Outbox.event))
        assert event["data"]["query"]["chars"] == len("How many days?")
        assert "How many days?" not in json.dumps(event)
        assert await db.scalar(select(func.count()).select_from(Citation)) == 1
    assert (await client.delete(f"/v1/sessions/{session_id}")).status_code == 204
    assert (await client.get(path)).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("low_score", [False, True])
async def test_no_context_never_calls_models_including_history(api, low_score):
    client, app = api
    session_id = await new_session(client)
    path = f"/v1/sessions/{session_id}/messages"
    if low_score:
        app.state.retrieval.results[0]["score_rerank"] = 0.01
    else:
        app.state.retrieval.results = []
    for _ in range(2):
        response = await client.post(
            path, json={"content": "Unknown"}, headers={"Idempotency-Key": str(uuid4())}
        )
        assert [name for name, _ in events(response)] == ["meta", "retrieval", "no_answer"]
    assert not app.state.models.calls and not app.state.models.rewrites


@pytest.mark.asyncio
async def test_acl_ownership_and_scope(api):
    client, _ = api
    session_id = await new_session(client, space_ids=["hr"])
    for user in ["bob:user:hr", "alice:user:other"]:
        headers = {"X-Dev-User": user}
        assert (await client.get(f"/v1/sessions/{session_id}", headers=headers)).status_code == 404
        assert (await client.get("/v1/sessions", headers=headers)).json()["items"] == []
    response = await client.post(
        "/v1/sessions", json={"space_ids": ["secret"]}, headers={"Idempotency-Key": str(uuid4())}
    )
    assert response.status_code == 403
    assert (await client.get("/v1/sessions?limit=101")).status_code == 422
    assert (await client.get("/v1/sessions?cursor=broken")).status_code == 422


@pytest.mark.asyncio
async def test_rewrite_failure_degrades_and_deletion_is_deduplicated(api, sessions):
    client, app = api
    session_id = await new_session(client)
    path = f"/v1/sessions/{session_id}/messages"
    for content in ["Leave?", "How much?"]:
        app.state.models.fail_rewrite = True
        response = await client.post(
            path, json={"content": content}, headers={"Idempotency-Key": str(uuid4())}
        )
        assert events(response)[-1][0] == "done"
    assert len(app.state.models.rewrites) == 1
    event = {
        "specversion": "1.0",
        "id": "delete-1",
        "type": "documents.deleted.v1",
        "data": {"document_id": "doc-1"},
    }
    async with sessions() as db, db.begin():
        assert await consume(db, event)
        assert not await consume(db, event)
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(ConsumedEvent)) == 1
        assert not list(await db.scalars(select(Citation).where(Citation.deleted.is_(False))))


@pytest.mark.asyncio
async def test_cancel_closes_upstream_and_persists_partial(api, sessions):
    client, app = api
    session_id = await new_session(client)
    async with sessions() as db, db.begin():
        parent = await db.get(Session, session_id)
        db.add(Message(id="cancel-me", session_id=session_id, role="assistant", space_ids=["hr"]))
    source = answer(
        app.state,
        Principal("alice", ("user",), ("hr",)),
        parent,
        SendMessageRequest(content="Leave?"),
        "cancel-me",
        [],
        {},
        "trace",
        ["hr"],
        None,
    )
    async for name, _ in source:
        if name == "delta":
            break
    await source.aclose()
    assert app.state.models.closed
    async with sessions() as db:
        item = await db.get(Message, "cancel-me")
        assert item.finish_reason == "error" and item.degraded
        assert item.content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,path,body",
    [
        ("GET", "/v1/sessions", None),
        ("POST", "/v1/sessions", {}),
        ("GET", "/v1/sessions/foreign", None),
        ("DELETE", "/v1/sessions/foreign", None),
        ("GET", "/v1/sessions/foreign/messages", None),
        ("POST", "/v1/sessions/foreign/messages", {"content": "Hello"}),
        ("POST", "/v1/messages/foreign/feedback", {"rating": "up"}),
    ],
)
async def test_every_endpoint_requires_verified_identity(method, path, body):
    app = create_app(Settings(auth_dev_mode=False, events_enabled=False))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.request(
            method, path, json=body, headers={"X-Dev-User": "alice:admin:hr", "Idempotency-Key": str(uuid4())}
        )
        assert response.status_code == 401
        validate(response.json(), "Problem")


@pytest.mark.asyncio
async def test_feedback_foreign_message_and_session_creation_idempotency(api):
    client, _ = api
    key = {"Idempotency-Key": str(uuid4())}
    first = await client.post("/v1/sessions", json={"title": "Leave"}, headers=key)
    second = await client.post("/v1/sessions", json={"title": "Leave"}, headers=key)
    assert first.json()["id"] == second.json()["id"]
    path = f"/v1/sessions/{first.json()['id']}/messages"
    response = await client.post(path, json={"content": "Leave?"}, headers={"Idempotency-Key": str(uuid4())})
    message_id = events(response)[0][1]["message_id"]
    response = await client.post(
        f"/v1/messages/{message_id}/feedback", json={"rating": "down"}, headers={"X-Dev-User": "bob:user:hr"}
    )
    assert response.status_code == 404
    response = await client.post(path, json={"content": ""}, headers={"Idempotency-Key": str(uuid4())})
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_search_failure_does_not_generate(api):
    client, app = api
    session_id = await new_session(client)

    async def unavailable(*args):
        raise TimeoutError()

    app.state.retrieval.search = unavailable
    response = await client.post(
        f"/v1/sessions/{session_id}/messages",
        json={"content": "Leave?"},
        headers={"Idempotency-Key": str(uuid4())},
    )
    stream = events(response)
    assert stream[-1][0] == "error" and stream[-1][1]["retryable"]
    assert not app.state.models.calls and not app.state.models.rewrites


@pytest.mark.asyncio
async def test_document_metadata_failure_degrades(api):
    client, app = api
    session_id = await new_session(client)

    async def unavailable(*args):
        raise RuntimeError("documents unavailable")

    app.state.documents.resolve = unavailable
    response = await client.post(
        f"/v1/sessions/{session_id}/messages",
        json={"content": "Leave?"},
        headers={"Idempotency-Key": str(uuid4())},
    )
    stream = events(response)
    assert stream[1][1]["degraded"]
    citation = next(data for event, data in stream if event == "citation")
    assert citation["title"] == "" and citation["anchor"]
