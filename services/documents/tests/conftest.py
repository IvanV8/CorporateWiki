import hashlib
import os
from pathlib import Path
from uuid import uuid4

import httpx
import jwt
import pytest
import pytest_asyncio
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from jsonschema import Draft202012Validator, FormatChecker, RefResolver
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.db.models import new_id, now
from app.domain.errors import Problem
from app.events.consumer import consume
from app.main import create_app

ROOT = Path(__file__).resolve().parents[3]
CONTRACT = yaml.safe_load((ROOT / "contracts/openapi/documents-service.yaml").read_text(encoding="utf-8"))


def normalize_nullable(schema):
    # The contract uses OpenAPI's nullable keyword alongside JSON Schema types.
    if isinstance(schema, dict):
        result = {key: normalize_nullable(value) for key, value in schema.items()}
        if result.get("nullable") and isinstance(result.get("type"), str):
            result["type"] = [result["type"], "null"]
        return result
    if isinstance(schema, list):
        return [normalize_nullable(value) for value in schema]
    return schema


CONTRACT = normalize_nullable(CONTRACT)


class FakeObjectStore:
    def __init__(self):
        self.objects = {}
        self.bucket_created = False
        self.copy_count = 0

    async def ensure_bucket(self):
        self.bucket_created = True

    async def check_ready(self):
        assert self.bucket_created

    async def presign(self, key, mime, size):
        return f"http://object-store.invalid/docs/{key}?expires=900"

    async def verify_and_copy(self, key, destination, mime, size, expected_sha):
        if key not in self.objects:
            raise Problem(422, "UPLOAD_NOT_FOUND")
        data, actual_mime = self.objects[key]
        sha = hashlib.sha256(data).hexdigest()
        if len(data) != size or actual_mime != mime or (expected_sha and expected_sha != sha):
            raise Problem(422, "UPLOAD_MISMATCH")
        self.objects[destination] = (data, mime)
        self.copy_count += 1
        return sha


def assert_schema(response, name):
    assert response.headers["content-type"].startswith("application/json")
    Draft202012Validator(
        CONTRACT["components"]["schemas"][name],
        resolver=RefResolver.from_schema(CONTRACT),
        format_checker=FormatChecker(),
    ).validate(response.json())


def assert_problem(response, status, code=None):
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    Draft202012Validator(
        CONTRACT["components"]["schemas"]["Problem"], format_checker=FormatChecker()
    ).validate(response.json())
    if code:
        assert response.json()["code"] == code


@pytest_asyncio.fixture
async def sessions():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL must point to an isolated docs or docs_test PostgreSQL database")
    if make_url(url).database not in {"docs", "docs_test"}:
        pytest.fail("Tests may only access a documents-owned database: docs or docs_test")
    schema = "documents_test_" + uuid4().hex
    admin = create_async_engine(url)
    async with admin.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema + ",public"}})
    try:
        async with engine.begin() as connection:

            def migrate(sync_connection):
                from alembic import command
                from alembic.config import Config

                config = Config(str(ROOT / "services/documents/alembic.ini"))
                config.attributes["connection"] = sync_connection
                command.upgrade(config, "head")
                command.upgrade(config, "head")

            # Each API fixture checks a real migration on an empty schema and a repeated upgrade.
            await connection.run_sync(migrate)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


@pytest.fixture
def signing_key():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private, public.decode()


@pytest_asyncio.fixture
async def api(sessions, signing_key):
    store = FakeObjectStore()
    settings = Settings(auth_dev_mode=True, events_enabled=False, act_keys={"test": signing_key[1]})
    app = create_app(settings=settings, object_store=store, sessions=sessions)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://documents"
        ) as client:
            yield client, store, sessions, app


ADMIN = {"X-Dev-User": "admin:admin:hr,finance"}
READER = {"X-Dev-User": "reader:employee:hr"}
OUTSIDER = {"X-Dev-User": "outsider:employee:other"}


def key(headers=ADMIN):
    return {**headers, "Idempotency-Key": str(uuid4())}


def ingest_token(signing_key):
    import time

    return jwt.encode(
        {
            "sub": "ingest",
            "actor_type": "service",
            "roles": [],
            "spaces": ["hr", "finance"],
            "iss": "access",
            "aud": "documents",
            "iat": int(time.time()),
            "exp": int(time.time()) + 60,
        },
        signing_key[0],
        algorithm="EdDSA",
        headers={"kid": "test"},
    )


async def upload(api, data=b"%PDF-1.7 sample policy", **overrides):
    client, store, *_ = api
    body = {"file_name": "policy.pdf", "mime": "application/pdf", "size_bytes": len(data), **overrides}
    response = await client.post("/v1/uploads", headers=key(), json=body)
    assert response.status_code == 201, response.text
    assert_schema(response, "UploadTicket")
    ticket = response.json()
    from urllib.parse import urlparse

    store.objects[urlparse(ticket["presigned_url"]).path.removeprefix("/docs/")] = (data, body["mime"])
    return ticket["upload_id"]


async def document(api, data=b"%PDF-1.7 sample policy", **overrides):
    upload_id = await upload(api, data)
    response = await api[0].post(
        "/v1/documents",
        headers=key(),
        json={
            "upload_id": upload_id,
            "space_id": "hr",
            "title": "Vacation policy",
            "doc_type": "policy",
            **overrides,
        },
    )
    assert response.status_code == 202, response.text
    assert_schema(response, "AcceptedDocument")
    return response.json()


async def completed(api, item, signing_key, event_id=None):
    client, _, sessions, _ = api
    document_id, version_id = item["document_id"], item["version_id"]
    number = item.get("version_no", 1)
    content = {
        "markdown": '<a id="chunk-one"></a>\n# Vacation policy',
        "toc": [{"title": "Vacation policy", "level": 1, "anchor": "#chunk-one"}],
        "chunk_anchors": [{"chunk_id": "one", "heading_path": "Vacation policy", "anchor": "#chunk-one"}],
        "page_count": 1,
    }
    response = await client.put(
        f"/internal/v1/documents/{document_id}/versions/{number}/content",
        json=content,
        headers={"X-Act-Token": ingest_token(signing_key)},
    )
    assert response.status_code == 204, response.text
    event = {
        "specversion": "1.0",
        "id": event_id or new_id(),
        "type": "ingest.completed.v1",
        "source": "ingest",
        "data": {
            "job_id": "job-1",
            "document_id": document_id,
            "version_id": version_id,
            "space_id": "hr",
            "namespace": "test",
            "chunk_count": 1,
            "duration_ms": 10,
            "embedding_model": "local",
            "occurred_at": now().isoformat(),
        },
    }
    async with sessions() as session, session.begin():
        assert await consume(session, event)
    return event, content
