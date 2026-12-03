import base64
import json
from datetime import UTC, datetime, timedelta

import pytest
from conftest import dev, seed
from sqlalchemy import select, update
from test_api import assert_problem
from test_database import sessions, state

from app.db.models import Outbox, Space, SpaceMember, User, UserRole
from app.db.repository import Repository
from app.domain.errors import AccessError


ROOT = dev("root", "admin")


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/v1/users", None),
    ("GET", "/v1/users/alice", None),
    ("PATCH", "/v1/users/alice", {"roles": ["editor"]}),
])
@pytest.mark.parametrize("token_role", ["viewer", "editor", "admin"])
async def test_user_admin_required(db_client, method, path, body, token_role):
    await seed(db_client, "alice")
    response = await db_client.request(method, path, json=body, headers=dev(roles=token_role))
    assert_problem(response, 403, "ADMIN_REQUIRED")


@pytest.mark.parametrize("method,body", [("GET", None), ("PATCH", {"roles": ["viewer"]})])
async def test_missing_user(db_client, method, body):
    await seed(db_client, "root", ["admin"])
    response = await db_client.request(method, "/v1/users/missing", json=body, headers=ROOT)
    assert_problem(response, 404, "USER_NOT_FOUND")


@pytest.mark.parametrize("body", [
    {}, {"roles": ["owner"]}, {"roles": None}, {"spaces": None}, {"roles": "admin"},
    {"roles": [1]}, {"spaces": [1]},
])
async def test_invalid_user_patch(client, body):
    response = await client.patch("/v1/users/alice", json=body, headers=ROOT)
    assert_problem(response, 422, "VALIDATION_ERROR")


@pytest.mark.parametrize("params", [
    {"limit": 0}, {"limit": 201}, {"q": "x" * 201}, {"role": "owner"},
])
async def test_invalid_user_query(client, params):
    assert_problem(await client.get("/v1/users", params=params, headers=ROOT), 422, "VALIDATION_ERROR")


@pytest.mark.parametrize("value", ["!bad", "", "W10", "bnVsbA", "e30",
                                     base64.urlsafe_b64encode(b'["2026-01-01", "a"]').decode()])
def test_invalid_cursor(value):
    with pytest.raises(AccessError) as error:
        Repository.parse_user_cursor(value)
    assert error.value.status == 422 and error.value.code == "VALIDATION_ERROR"


async def test_user_pagination_filters_and_memberships(db_client):
    await seed(db_client, "root", ["admin"])
    for name in ("dave", "carol", "bob", "alice"):
        await seed(db_client, name, ["editor"], ["private"])
    instant = datetime(2026, 1, 1, tzinfo=UTC)
    async with sessions(db_client)() as session, session.begin():
        await session.execute(update(User).values(created_at=instant))
        await session.execute(update(User).where(User.id == "dave").values(
            created_at=instant + timedelta(seconds=1),
        ))
        session.add(Space(id="shared", slug="shared", title="Everyone", acl_policy="all_employees"))
        # A membership's role is not a User.roles entry.
        await session.execute(update(SpaceMember).where(SpaceMember.user_id == "alice").values(role="admin"))
    ids = []
    cursor = None
    while True:
        params = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        response = await db_client.get("/v1/users", params=params, headers=ROOT)
        assert response.status_code == 200, response.text
        page = response.json()
        ids.extend(item["id"] for item in page["items"])
        cursor = page.get("next_cursor")
        if cursor is None:
            break
    assert ids == ["alice", "bob", "carol", "root", "dave"]
    response = await db_client.get("/v1/users", params={"q": "ALICE@EXAMPLE", "role": "editor",
                                                        "space_id": "private"}, headers=ROOT)
    assert [item["id"] for item in response.json()["items"]] == ["alice"]
    alice = (await db_client.get("/v1/users/alice", headers=ROOT)).json()
    assert alice["roles"] == ["editor"] and alice["spaces"] == ["private"]
    for params in ({"q": "no match"}, {"q": "%"}, {"q": "_"}, {"space_id": "shared"},
                   {"role": "viewer"}, {"q": "alice", "role": "admin"}):
        response = await db_client.get("/v1/users", params=params, headers=ROOT)
        assert response.status_code == 200 and response.json()["items"] == []
    assert_problem(await db_client.get("/v1/users?cursor=bad!", headers=ROOT), 422, "VALIDATION_ERROR")


async def test_patch_replaces_sets_and_emits_atomic_events(db_client):
    await seed(db_client, "root", ["admin"])
    await seed(db_client, "alice", ["viewer"], ["private"])
    # Populate the scope cache before changing permissions.
    old_scope = (await db_client.get("/internal/v1/principals/alice/scope", headers=ROOT)).json()
    version, count = await state(db_client)
    body = {"roles": ["editor", "editor"], "spaces": ["hr", "hr"]}
    response = await db_client.patch("/v1/users/alice", json=body, headers=ROOT)
    assert response.status_code == 200, response.text
    assert response.json()["roles"] == ["editor"] and response.json()["spaces"] == ["hr"]
    assert await state(db_client) == (version + 1, count + 2)
    scope = (await db_client.get("/internal/v1/principals/alice/scope", headers=ROOT)).json()
    assert scope["spaces"] == ["hr"] and "editor" in scope["roles"]
    assert scope["spaces_version"] == old_scope["spaces_version"] + 1
    async with sessions(db_client)() as session:
        event = await session.scalar(select(Outbox).where(Outbox.event_type == "access.user.changed.v1"))
        assert event.payload["specversion"] == "1.0" and event.published_at is None
        assert event.payload["data"] == {"actor": {"type": "user", "id": "root"},
                                         "user_id": "alice", "changed_fields": ["roles", "spaces"]}
        roles = list((await session.scalars(select(UserRole.role).where(
            UserRole.user_id == "alice",
        ))).all())
        assert roles == ["editor"]
    # Identical requests are no-ops; an omitted field remains unchanged.
    assert (await db_client.patch("/v1/users/alice", json=body, headers=ROOT)).status_code == 200
    assert await state(db_client) == (version + 1, count + 2)
    response = await db_client.patch("/v1/users/alice", json={"roles": []}, headers=ROOT)
    assert response.json()["roles"] == [] and response.json()["spaces"] == ["hr"]
    response = await db_client.patch("/v1/users/alice", json={"spaces": []}, headers=ROOT)
    assert response.json()["roles"] == [] and response.json()["spaces"] == []


async def test_patch_self_demotion_and_invalid_space_are_atomic(db_client):
    await seed(db_client, "root", ["admin"])
    await seed(db_client, "alice", ["viewer"])
    before = await state(db_client)
    response = await db_client.patch("/v1/users/root", json={"roles": [], "spaces": []}, headers=ROOT)
    assert_problem(response, 409, "SELF_DEMOTION")
    assert await state(db_client) == before
    root = (await db_client.get("/v1/users/root", headers=ROOT)).json()
    assert root["roles"] == ["admin"] and root["spaces"] == ["hr"]
    for body in ({"roles": ["invalid"], "spaces": []}, {"roles": ["editor"], "spaces": ["missing"]}):
        response = await db_client.patch("/v1/users/alice", json=body, headers=ROOT)
        assert_problem(response, 422, "VALIDATION_ERROR")
        assert await state(db_client) == before
        alice = (await db_client.get("/v1/users/alice", headers=ROOT)).json()
        assert alice["roles"] == ["viewer"] and alice["spaces"] == ["hr"]
    assert (await db_client.patch("/v1/users/root", json={"roles": ["admin", "editor"]},
                                  headers=ROOT)).status_code == 200


async def test_patch_failure_rolls_back_roles_memberships_and_events(db_client, monkeypatch):
    await seed(db_client, "root", ["admin"])
    await seed(db_client, "alice", ["viewer"], ["private"])
    before = await state(db_client)
    original = Repository.changed

    async def fail_after_event(self, *args, **kwargs):
        await original(self, *args, **kwargs)
        await self.session.flush()
        raise RuntimeError("Injected failure after writing roles and policy event")

    monkeypatch.setattr(Repository, "changed", fail_after_event)
    response = await db_client.patch("/v1/users/alice", headers=ROOT,
                                     json={"roles": ["editor"], "spaces": ["hr"]})
    assert_problem(response, 500, "INTERNAL_ERROR")
    assert await state(db_client) == before
    alice = (await db_client.get("/v1/users/alice", headers=ROOT)).json()
    assert alice["roles"] == ["viewer"] and alice["spaces"] == ["private"]


async def test_role_change_refreshes_new_tokens_and_rechecks_admin(db_client):
    await seed(db_client, "root", ["admin"])
    await seed(db_client, "alice", ["admin"])
    issued = await db_client.post("/v1/tokens:act", json={"subject": "alice"}, headers=ROOT)
    old_token = issued.json()["token"]
    response = await db_client.patch("/v1/users/alice", json={"roles": ["editor"]}, headers=ROOT)
    assert response.status_code == 200
    assert_problem(await db_client.get("/v1/users", headers={"X-Act-Token": old_token}),
                   403, "ADMIN_REQUIRED")
    issued = await db_client.post("/v1/tokens:act", json={"subject": "alice"}, headers=ROOT)
    # Inspect the signed token through the service's verifier.
    actor = db_client._transport.app.state.tokens.verify(issued.json()["token"])
    assert "editor" in actor.roles and "admin" not in actor.roles


def test_cursor_roundtrip():
    user = User(id="user-with-unicode-ю", created_at=datetime(2026, 1, 1, tzinfo=UTC))
    cursor = Repository.user_cursor(user)
    assert Repository.parse_user_cursor(cursor) == (user.created_at, user.id)
    assert json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))[1] == user.id
