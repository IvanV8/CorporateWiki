import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
import yaml
from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from jsonschema import Draft202012Validator, FormatChecker
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.main import create_app

ROOT = Path(__file__).resolve().parents[3]
ADMIN = {"X-Dev-User": "reviewer:admin:hr,finance"}
EDITOR = {"X-Dev-User": "curator:editor:hr"}
READER = {"X-Dev-User": "reader:employee:hr"}
OUTSIDER = {"X-Dev-User": "outsider:admin,editor:engineering"}


def normalize_nullable(schema):
    # The OpenAPI 3.1 file uses the OpenAPI 3.0 nullable keyword.
    if isinstance(schema, dict):
        result = {key: normalize_nullable(value) for key, value in schema.items()}
        if result.get("nullable") and isinstance(result.get("type"), str):
            result["type"] = [result["type"], "null"]
        return result
    if isinstance(schema, list):
        return [normalize_nullable(value) for value in schema]
    return schema


CONTRACT = normalize_nullable(
    yaml.safe_load((ROOT / "contracts/openapi/dataset-service.yaml").read_text(encoding="utf-8"))
)


def validate_body(response, schema_name):
    Draft202012Validator(
        {"components": CONTRACT["components"], "$ref": f"#/components/schemas/{schema_name}"},
        format_checker=FormatChecker(),
    ).validate(response.json())


def assert_json(response, status, schema_name):
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/json")
    validate_body(response, schema_name)
    return response.json()


def assert_problem(response, status, code=None):
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    validate_body(response, "Problem")
    body = response.json()
    assert body["status"] == status
    assert body["code"]
    if code is not None:
        assert body["code"] == code
    return body


def keyed(headers=EDITOR):
    return {**headers, "Idempotency-Key": str(uuid4())}


@pytest_asyncio.fixture
async def sessions():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to an isolated dataset or dataset_test PostgreSQL database")
    if make_url(url).database not in {"dataset", "dataset_test"}:
        pytest.fail("Tests may only use a dataset-owned database: dataset or dataset_test")

    schema = f"dataset_test_{uuid4().hex}"
    admin = create_async_engine(url)
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    try:
        async with admin.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        async with engine.begin() as connection:

            def migrate(sync_connection):
                config = Config(str(ROOT / "services/dataset/alembic.ini"))
                config.attributes["connection"] = sync_connection
                command.upgrade(config, "head")
                command.upgrade(config, "head")

            await connection.run_sync(migrate)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await admin.dispose()


@pytest.fixture
def signing_key():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private, public.decode()


@pytest_asyncio.fixture
async def client(sessions):
    app = create_app(settings=Settings(auth_dev_mode=True, events_enabled=False), sessions=sessions)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://dataset"
    ) as api:
        yield api


async def create_dataset(client, **body):
    response = await client.post("/v1/datasets", headers=keyed(), json={"name": "Support answers", **body})
    return assert_json(response, 201, "Dataset")


async def create_example(client, dataset_id, **body):
    response = await client.post(
        f"/v1/datasets/{dataset_id}/examples",
        headers=keyed(),
        json={"question": "How do I request leave?", "reference_answer": "Open the HR portal.", **body},
    )
    return assert_json(response, 201, "Example")
