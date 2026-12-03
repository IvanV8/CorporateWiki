"""Validate HTTP responses against unchanged contracts using acceptance tooling.

PyYAML/jsonschema are intentionally not service dependencies. These checks skip
when the lead's acceptance environment does not provide those validators.
"""
import json
from pathlib import Path

import pytest
from conftest import dev, seed
from sqlalchemy import select

from app.db.models import Outbox


@pytest.fixture
def contract():
    yaml = pytest.importorskip("yaml", reason="OpenAPI validation needs acceptance PyYAML tooling")
    path = Path(__file__).resolve().parents[3] / "contracts/openapi/access-service.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def validate(contract, response, path, method):
    jsonschema = pytest.importorskip("jsonschema", reason="Schema validation needs acceptance tooling")
    response_spec = contract["paths"][path][method]["responses"][str(response.status_code)]
    if "$ref" in response_spec:
        response_spec = contract["components"]["responses"][response_spec["$ref"].rsplit("/", 1)[1]]
    schema = response_spec.get("content", {}).get("application/json", {}).get("schema")
    if schema:
        root = {**schema, "components": contract["components"]}
        jsonschema.Draft202012Validator(
            root, format_checker=jsonschema.FormatChecker(),
        ).validate(response.json())


async def test_response_schemas(db_client, contract):
    await seed(db_client, "root", ["admin"])
    await seed(db_client, "alice")
    root = dev("root", "admin")
    cases = [
        ("/healthz", "get", "/healthz", None),
        ("/readyz", "get", "/readyz", None),
        ("/v1/me", "get", "/v1/me", None),
        ("/v1/users", "get", "/v1/users", None),
        ("/v1/users/{userId}", "get", "/v1/users/alice", None),
        ("/v1/users/{userId}", "patch", "/v1/users/alice", {"roles": ["editor"]}),
        ("/v1/spaces", "get", "/v1/spaces", None),
        ("/v1/spaces", "post", "/v1/spaces",
         {"slug": "new-space", "title": "New space", "acl_policy": "all_employees"}),
        ("/v1/spaces/{spaceId}/members", "get", "/v1/spaces/hr/members", None),
        ("/v1/spaces/{spaceId}/members", "put", "/v1/spaces/hr/members",
         {"user_id": "alice", "role": "editor"}),
        ("/v1/tokens:act", "post", "/v1/tokens:act", {"subject": "alice"}),
        ("/v1/authorize", "post", "/v1/authorize",
         {"subject": "alice", "action": "document.read", "resource": {"type": "space", "id": "hr"}}),
        ("/internal/v1/principals/{userId}/scope", "get", "/internal/v1/principals/alice/scope", None),
    ]
    for path, method, url, body in cases:
        response = await db_client.request(method, url, json=body, headers=root)
        assert response.status_code in (200, 201), response.text
        validate(contract, response, path, method)


@pytest.fixture
def event_schema():
    path = Path(__file__).resolve().parents[3] / "contracts/schemas/access.policy.changed.v1.json"
    return json.loads(path.read_text(encoding="utf-8"))


async def test_published_event_schema(db_client, event_schema):
    jsonschema = pytest.importorskip("jsonschema")
    await seed(db_client, "alice")
    schema = event_schema
    async with db_client._transport.app.state.sessions() as session:
        event = await session.scalar(select(Outbox))
        jsonschema.Draft202012Validator(
            schema, format_checker=jsonschema.FormatChecker(),
        ).validate(event.payload["data"])
        assert {
            "specversion", "id", "source", "type", "time", "datacontenttype", "data",
        } <= event.payload.keys()
