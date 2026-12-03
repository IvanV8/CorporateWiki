import pytest
from conftest import dev

from app.api.dependencies import repository
from app.domain.errors import AccessError

PROTECTED = [
    ("GET", "/v1/users", None),
    ("GET", "/v1/users/alice", None),
    ("PATCH", "/v1/users/alice", {"roles": ["viewer"]}),
    ("GET", "/v1/me", None),
    ("GET", "/v1/spaces", None),
    ("POST", "/v1/spaces", {"slug": "hr", "title": "HR", "acl_policy": "explicit"}),
    ("GET", "/v1/spaces/hr/members", None),
    ("PUT", "/v1/spaces/hr/members", {"user_id": "alice", "role": "viewer"}),
    ("POST", "/v1/authorize", {"subject": "alice", "action": "chat.ask", "resource": {"type": "global"}}),
    ("GET", "/internal/v1/principals/alice/scope", None),
]


def assert_problem(response, status, code):
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["status"] == status and body["code"] == code
    assert body["type"].startswith("https://") and body["title"]
    assert body["trace_id"]


@pytest.mark.parametrize("method,path,body", PROTECTED)
async def test_auth_required(client, method, path, body):
    assert_problem(await client.request(method, path, json=body), 401, "UNAUTHORIZED")


@pytest.mark.parametrize("method,path,body", PROTECTED)
async def test_dev_header_ignored_when_disabled(client, method, path, body):
    client._transport.app.state.settings.auth_dev_mode = False
    response = await client.request(method, path, json=body, headers=dev())
    assert_problem(response, 401, "UNAUTHORIZED")


async def test_health_metrics_and_unmatched_route(client):
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    assert (await client.get("/metrics")).status_code == 200
    assert_problem(await client.get("/v1/spaces/foreign"), 404, "NOT_FOUND")
    assert (await client.get("/openapi.json")).status_code == 404


async def test_gateway_identity_cannot_be_spoofed(client):
    client._transport.app.state.settings.auth_dev_mode = False
    response = await client.post("/v1/tokens:act", json={"subject": "alice"}, headers={
        "X-Client-Cert": "gateway", "X-Forwarded-Client-Cert": "gateway",
    })
    assert_problem(response, 403, "FORBIDDEN")


async def test_dev_seed_hidden_in_prod(client):
    client._transport.app.state.settings.env = "prod"
    response = await client.post("/internal/dev/users", json={})
    assert_problem(response, 404, "NOT_FOUND")


@pytest.mark.parametrize("path,body", [
    ("/v1/spaces", {"slug": "BAD", "title": "x", "acl_policy": "explicit"}),
    ("/v1/authorize", {"subject": "alice", "action": "anything", "resource": {"type": "global"}}),
    ("/v1/authorize", {"subject": "alice", "action": "chat.ask", "resource": {"type": "bad"}}),
])
async def test_validation_is_problem(client, path, body):
    assert_problem(await client.post(path, json=body, headers=dev()), 422, "VALIDATION_ERROR")


async def test_fail_closed(client):
    async def unavailable():
        raise AccessError(503, "DATABASE_UNAVAILABLE", "Database offline")
    client._transport.app.dependency_overrides[repository] = unavailable
    response = await client.post("/v1/authorize", headers=dev(), json={
        "subject": "alice", "action": "document.read", "resource": {"type": "space", "id": "hr"},
    })
    assert_problem(response, 503, "DATABASE_UNAVAILABLE")
