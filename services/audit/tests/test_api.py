from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker

from app.config import Settings
from app.main import create_app

CONTRACT = Path(__file__).resolve().parents[3] / "contracts/openapi/audit-service.yaml"
PRIVATE_PATHS = [
    "/v1/events",
    "/v1/events/event-1",
    "/v1/events/export?from=2026-12-01T00:00:00Z&to=2026-12-02T00:00:00Z",
    "/internal/v1/events",
]


@pytest.mark.parametrize("dev", [False, True])
@pytest.mark.parametrize("path", PRIVATE_PATHS)
async def test_auth_required_and_production_ignores_dev_header(path, dev):
    app = create_app(Settings(auth_dev_mode=dev))
    headers = {} if dev else {"X-Dev-User": "u:admin:space-1"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://audit") as client:
        response = await (
            client.post(path, headers=headers, json={"events": []})
            if path.startswith("/internal")
            else client.get(path, headers=headers)
        )
    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"


@pytest.mark.parametrize("path", PRIVATE_PATHS)
async def test_admin_required(path):
    app = create_app(Settings(auth_dev_mode=True))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://audit") as client:
        headers = {"X-Dev-User": "u:viewer:space-1"}
        response = await (
            client.post(path, headers=headers, json={"events": []})
            if path.startswith("/internal")
            else client.get(path, headers=headers)
        )
    assert response.status_code == 403


async def test_batch_is_sanitized_and_response_conforms():
    app = create_app(Settings(auth_dev_mode=True))
    accept = AsyncMock(side_effect=[True, False])
    app.state.worker = SimpleNamespace(accept=accept)
    event = {
        "event_id": "e",
        "occurred_at": "2026-12-01T10:00:00Z",
        "action": "document.deleted",
        "outcome": "success",
        "details": {"space_id": "space-1", "content": "secret"},
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://audit") as client:
        response = await client.post(
            "/internal/v1/events", json={"events": [event, event]}, headers={"X-Dev-User": "u:admin:space-1"}
        )
    assert response.status_code == 202
    assert response.json() == {"accepted": 1, "duplicated": 1}
    assert "content" not in accept.call_args_list[0].args[0].details
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    schema = contract["paths"]["/internal/v1/events"]["post"]["responses"]["202"]["content"][
        "application/json"
    ]["schema"]
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(response.json())


@pytest.mark.parametrize(
    "path",
    [
        "/v1/events?limit=201",
        "/v1/events?cursor=bogus",
        "/v1/events?entity_type=unknown",
        "/v1/events?outcome=unknown",
        "/v1/events/export?from=2026-12-02T00:00:00Z&to=2026-12-01T00:00:00Z",
    ],
)
async def test_validation_is_problem_json(path):
    app = create_app(Settings(auth_dev_mode=True))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://audit") as client:
        response = await client.get(path, headers={"X-Dev-User": "u:admin:space-1"})
    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"


async def test_batch_forbidden_space():
    app = create_app(Settings(auth_dev_mode=True))
    event = {
        "event_id": "e",
        "occurred_at": "2026-12-01T10:00:00Z",
        "action": "test",
        "outcome": "success",
        "details": {"space_id": "other"},
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://audit") as client:
        response = await client.post(
            "/internal/v1/events", json={"events": [event]}, headers={"X-Dev-User": "u:admin:space-1"}
        )
    assert response.status_code == 403


def test_operation_ids_exactly_match_contract():
    expected = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))["paths"]
    actual = create_app(Settings()).openapi()["paths"]
    for path, methods in expected.items():
        for method, operation in methods.items():
            if method == "parameters":
                continue
            assert actual[path][method]["operationId"] == operation["operationId"]


async def test_large_export_is_queued():
    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def begin(self):
            return self

        async def scalar(self, statement):
            return 50001

        execute = AsyncMock()

    app = create_app(Settings(auth_dev_mode=True))
    session = Session()
    app.state.sessions = lambda: session
    app.state.exports = SimpleNamespace(url=lambda key: "http://s3.internal/" + key)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://audit") as client:
        result = await client.get(
            "/v1/events/export?from=2026-12-01T00:00:00Z&to=2027-01-01T00:00:00Z",
            headers={"X-Dev-User": "u:admin:space-1"},
        )
    assert result.status_code == 202
    assert result.json()["export_id"]
    session.execute.assert_awaited_once()


async def test_health_metrics_and_not_ready():
    app = create_app(Settings())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://audit") as client:
        assert (await client.get("/healthz")).status_code == 200
        assert "audit_write_errors_total" in (await client.get("/metrics")).text
        response = await client.get("/readyz")
        assert response.status_code == 503
        assert response.json()["code"] == "NOT_READY"
