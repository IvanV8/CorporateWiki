from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import jwt
import pytest
from conftest import ADMIN, CONTRACT, EDITOR, assert_json, assert_problem
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_operation_ids_and_health():
    app = create_app(settings=Settings(events_enabled=False))

    def operations(document):
        return {
            (path, method): operation["operationId"]
            for path, methods in document["paths"].items()
            for method, operation in methods.items()
            if method in {"get", "post", "patch", "delete"}
        }

    assert operations(app.openapi()) == operations(CONTRACT)
    client = TestClient(app)
    assert client.get("/healthz").status_code == 200
    assert client.get("/metrics").status_code == 200


async def test_ready_with_database(client):
    response = await client.get("/readyz")
    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/v1/datasets", None),
        ("POST", "/v1/datasets", {"name": "Private dataset"}),
        ("GET", "/v1/datasets/missing", None),
        ("PATCH", "/v1/datasets/missing", {"name": "Private dataset"}),
        ("DELETE", "/v1/datasets/missing", None),
        ("GET", "/v1/datasets/missing/examples", None),
        ("POST", "/v1/datasets/missing/examples", {"question": "Question", "reference_answer": "Answer"}),
        ("GET", "/v1/examples/missing", None),
        ("PATCH", "/v1/examples/missing", {"question": "New question"}),
        ("DELETE", "/v1/examples/missing", None),
        ("POST", "/v1/datasets/missing/import:preview", {"format": "csv", "content_base64": ""}),
        ("POST", "/v1/datasets/missing/import", {"format": "csv", "content_base64": ""}),
    ],
)
def test_business_routes_require_auth(method, path, body):
    api = TestClient(create_app(settings=Settings(auth_dev_mode=True, events_enabled=False)))
    response = api.request(method, path, headers={"Idempotency-Key": str(uuid4())}, json=body)
    assert_problem(response, 401)


def test_dev_header_disabled():
    api = TestClient(create_app(settings=Settings(auth_dev_mode=False, events_enabled=False)))
    assert_problem(api.get("/v1/datasets", headers=ADMIN), 401)


async def test_signed_act_token(sessions, signing_key):
    settings = Settings(auth_dev_mode=False, events_enabled=False, act_keys={"test": signing_key[1]})
    app = create_app(settings=settings, sessions=sessions)
    now = datetime.now(UTC)
    claims = {
        "sub": "signed-curator",
        "roles": ["editor"],
        "spaces": ["hr"],
        "iss": settings.act_issuer,
        "aud": settings.act_audience,
        "iat": now,
        "exp": now + timedelta(minutes=1),
    }

    def act(audience):
        return jwt.encode(
            {**claims, "aud": audience}, signing_key[0], algorithm="EdDSA", headers={"kid": "test"}
        )

    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://dataset"
    ) as api:
        headers = {**EDITOR, "X-Act-Token": act(settings.act_audience), "Idempotency-Key": str(uuid4())}
        created = await api.post(
            "/v1/datasets", headers=headers, json={"name": "Token-authenticated dataset"}
        )
        assert assert_json(created, 201, "Dataset")["created_by"] == "signed-curator"
        refused = await api.get("/v1/datasets", headers={"X-Act-Token": act("retrieval")})
        assert_problem(refused, 401)
