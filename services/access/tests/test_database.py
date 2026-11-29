import json
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from conftest import dev, seed
from sqlalchemy import func, select, update
from test_api import assert_problem
from test_policy import MATRIX

from app.db.models import ConsumedEvent, DeadLetter, Outbox, PolicyState, SigningKey, Space
from app.events.relay import consume_once, relay_batch


def sessions(client):
    return client._transport.app.state.sessions


async def state(client):
    async with sessions(client)() as session:
        return (await session.scalar(select(PolicyState.version)),
                await session.scalar(select(func.count()).select_from(Outbox)))


async def test_seed_idempotency_and_scope_union(db_client):
    assert (await seed(db_client, "alice")).status_code == 201
    before = await state(db_client)
    assert (await seed(db_client, "alice")).status_code == 200
    assert await state(db_client) == before
    async with sessions(db_client)() as session, session.begin():
        session.add(Space(id="shared", slug="shared", title="Everyone", acl_policy="all_employees"))
        session.add(Space(id="private", slug="private", title="Private", acl_policy="explicit"))
        await session.execute(update(PolicyState).values(version=PolicyState.version + 1))
    profile = await db_client.get("/v1/me", headers=dev())
    assert profile.status_code == 200
    assert set(profile.json()["spaces"]) == {"hr", "shared"}
    response = await db_client.get("/v1/spaces", headers=dev(spaces="hr,shared"))
    assert response.status_code == 200
    assert {space["id"] for space in response.json()["items"]} == {"hr", "shared"}
    # Even a forged dev narrowing scope cannot expand current database membership.
    response = await db_client.get("/v1/spaces", headers=dev(spaces="private"))
    assert response.json()["items"] == []
    assert_problem(await db_client.get("/v1/spaces/private"), 404, "NOT_FOUND")


async def test_create_space_admin_idempotency_and_conflict(db_client):
    await seed(db_client, "alice")
    await seed(db_client, "root", ["admin"])
    body = {"slug": "new-space", "title": "New", "acl_policy": "space_members"}
    assert_problem(await db_client.post("/v1/spaces", json=body, headers=dev()), 403, "FORBIDDEN")
    headers = {**dev("root", "admin"), "Idempotency-Key": "request-1"}
    first = await db_client.post("/v1/spaces", json=body, headers=headers)
    assert first.status_code == 201, first.text
    before = await state(db_client)
    replay = await db_client.post("/v1/spaces", json=body, headers=headers)
    assert replay.status_code == 201 and replay.json() == first.json()
    assert await state(db_client) == before
    conflict = await db_client.post("/v1/spaces", json={**body, "title": "Different"}, headers=headers)
    assert_problem(conflict, 409, "IDEMPOTENCY_CONFLICT")
    # Token-only admin is not sufficient: defense in depth rechecks global DB role.
    assert_problem(await db_client.post("/v1/spaces", json=body, headers=dev("alice", "admin")),
                   403, "FORBIDDEN")


async def test_membership_version_outbox_and_cache_invalidation(db_client):
    await seed(db_client, "root", ["admin"])
    await seed(db_client, "alice", spaces=["other"])
    headers = dev("root", "admin")
    old_scope = await db_client.get("/internal/v1/principals/alice/scope", headers=headers)
    assert old_scope.json()["spaces"] == ["other"]
    before_version, before_count = await state(db_client)
    body = {"user_id": "alice", "role": "editor"}
    response = await db_client.put("/v1/spaces/hr/members", json=body, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["added_at"]
    assert await state(db_client) == (before_version + 1, before_count + 1)
    scope = await db_client.get("/internal/v1/principals/alice/scope", headers=headers)
    assert set(scope.json()["spaces"]) == {"hr", "other"}
    assert scope.json()["spaces_version"] == before_version + 1
    response = await db_client.put("/v1/spaces/hr/members", json=body, headers=headers)
    assert response.status_code == 200
    assert await state(db_client) == (before_version + 1, before_count + 1)
    async with sessions(db_client)() as session:
        event = await session.scalar(select(Outbox).where(
            Outbox.payload["data"]["change_type"].astext == "member_added",
        ))
        assert event.payload["data"]["subject_id"] == "alice"
        assert event.payload["data"]["policy_version"] == before_version + 1
        assert event.published_at is None
    response = await db_client.get("/v1/spaces/hr/members", headers=headers)
    assert response.status_code == 200
    assert {item["user_id"] for item in response.json()["items"]} == {"alice", "root"}


async def test_membership_rollback_keeps_policy_and_outbox_atomic(db_client):
    from app.db.repository import Repository
    from app.domain.tokens import Actor
    await seed(db_client, "root", ["admin"])
    await seed(db_client, "alice", spaces=["other"])
    before = await state(db_client)
    async with sessions(db_client)() as session:
        repo = Repository(session, db_client._transport.app.state.cache)
        await repo.set_member("hr", {"user_id": "alice", "role": "editor"}, Actor("root", ["admin"], ["hr"]))
        await session.rollback()
    assert await state(db_client) == before
    result = await db_client.get("/internal/v1/principals/alice/scope", headers=dev("root", "admin"))
    assert result.json()["spaces"] == ["other"]


@pytest.mark.parametrize("path,method,body", [
    ("/v1/spaces/hr/members", "GET", None),
    ("/v1/spaces/hr/members", "PUT", {"user_id": "alice", "role": "viewer"}),
    ("/internal/v1/principals/root/scope", "GET", None),
])
async def test_non_admin_forbidden(db_client, path, method, body):
    await seed(db_client, "alice")
    response = await db_client.request(method, path, json=body, headers=dev())
    assert_problem(response, 403, "FORBIDDEN")


async def test_missing_and_foreign_members_are_hidden(db_client):
    await seed(db_client, "root", ["admin"])
    await seed(db_client, "alice", spaces=["private"])
    headers = dev("root", "admin", "hr,private,missing")
    for space in ("private", "missing"):
        assert_problem(await db_client.get(f"/v1/spaces/{space}/members", headers=headers), 404, "NOT_FOUND")
    response = await db_client.put("/v1/spaces/hr/members", headers=headers,
                                   json={"user_id": "missing", "role": "viewer"})
    assert_problem(response, 404, "NOT_FOUND")


@pytest.mark.parametrize("role,index", [("viewer", 0), ("editor", 1), ("admin", 2)])
@pytest.mark.parametrize("action,expected", MATRIX.items())
async def test_authorize_api_matrix(db_client, role, index, action, expected):
    await seed(db_client, "alice", [role])
    response = await db_client.post("/v1/authorize", headers=dev(roles=role), json={
        "subject": "alice", "action": action, "resource": {"type": "document", "space_id": "hr"},
    })
    assert response.status_code == 200, response.text
    assert response.json()["allow"] is expected[index]
    assert response.json()["policy_version"] >= 1


async def test_issue_token_uses_current_scope_and_active_key(db_client):
    await seed(db_client, "root", ["admin"])
    await seed(db_client, "alice")
    headers = dev("root", "admin")
    response = await db_client.post(
        "/v1/tokens:act", json={"subject": "alice", "session_id": "s1"}, headers=headers,
    )
    assert response.status_code == 200, response.text
    settings = db_client._transport.app.state.settings
    claims = jwt.decode(response.json()["token"], settings.act_keys["test"],
                        algorithms=["EdDSA"], audience="consultant-internal")
    assert claims["sub"] == "alice" and claims["spaces"] == ["hr"]
    assert claims["exp"] - claims["iat"] == 60
    assert response.json()["token_type"] == "Bearer"  # noqa: S105 - OAuth token type, not a secret.
    for invalid in ({"subject": "alice", "ttl_seconds": 121}, {"subject": "alice", "aud": "documents"}):
        assert_problem(await db_client.post("/v1/tokens:act", json=invalid, headers=headers),
                       422, "VALIDATION_ERROR")
    async with sessions(db_client)() as session, session.begin():
        await session.execute(update(SigningKey).values(active=False))
    response = await db_client.post("/v1/tokens:act", json={"subject": "alice"}, headers=headers)
    assert_problem(response, 503, "SIGNING_UNAVAILABLE")


async def test_double_delivery_is_noop(db_client):
    before = await state(db_client)
    event = {"specversion": "1.0", "id": "event-1", "type": "documents.deleted.v1",
             "source": "documents", "data": {"document_id": "doc-1"}}
    async with sessions(db_client)() as session, session.begin():
        assert await consume_once(session, event)
    async with sessions(db_client)() as session, session.begin():
        assert not await consume_once(session, event)
    assert await state(db_client) == before
    async with sessions(db_client)() as session:
        assert await session.scalar(select(func.count()).select_from(ConsumedEvent)) == 1


async def test_relay_marks_only_after_ack_and_moves_failure_to_dlq(db_client):
    await seed(db_client, "alice")
    published = []

    async def accepted(subject, data, headers):
        published.append((subject, json.loads(data), headers))

    await relay_batch(sessions(db_client), accepted)
    await relay_batch(sessions(db_client), accepted)
    assert len(published) == 1
    assert published[0][2]["Nats-Msg-Id"] == published[0][1]["id"]
    await seed(db_client, "bob")

    async def offline(*args, **kwargs):
        raise ConnectionError("NATS offline")

    for _ in range(5):
        async with sessions(db_client)() as session, session.begin():
            await session.execute(
                update(Outbox).values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1)),
            )
        await relay_batch(sessions(db_client), offline)
    async with sessions(db_client)() as session:
        assert await session.scalar(select(func.count()).select_from(DeadLetter)) == 1
        failed = await session.scalar(select(Outbox).where(Outbox.attempts == 5))
        assert failed.published_at is None


async def test_readiness_real_database_and_connection_failure(db_client):
    from sqlalchemy.exc import OperationalError
    assert (await db_client.get("/readyz")).status_code == 200

    class OfflineSession:
        async def __aenter__(self):
            raise OperationalError("connect", {}, ConnectionError())

        async def __aexit__(self, *args):
            pass

    db_client._transport.app.state.sessions = OfflineSession
    assert_problem(await db_client.get("/readyz"), 503, "DATABASE_UNAVAILABLE")
    response = await db_client.post("/v1/authorize", headers=dev(), json={
        "subject": "alice", "action": "chat.ask", "resource": {"type": "space", "id": "hr"},
    })
    assert_problem(response, 503, "DATABASE_UNAVAILABLE")
