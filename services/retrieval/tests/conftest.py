import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
import yaml
from fakeredis.aioredis import FakeRedis
from jsonschema import Draft202012Validator, FormatChecker, RefResolver
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.main import create_app

ROOT = Path(__file__).resolve().parents[3]
CONTRACT = yaml.safe_load(
    (ROOT / "contracts/openapi/retrieval-service.yaml").read_text(encoding="utf-8")
)
ADMIN = {"X-Dev-User": "admin:admin:hr,finance"}
READER = {"X-Dev-User": "reader:employee:hr"}
OUTSIDER = {"X-Dev-User": "outsider:employee:other"}


def validate_schema(payload, schema):
    Draft202012Validator(
        schema, resolver=RefResolver.from_schema(CONTRACT), format_checker=FormatChecker()
    ).validate(payload)


def assert_response(response, path, method, status=200):
    assert response.status_code == status, response.text
    spec = CONTRACT["paths"][path][method]["responses"][str(status)]
    if "content" in spec:
        validate_schema(response.json(), spec["content"]["application/json"]["schema"])


def assert_problem(response, status, code=None):
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    validate_schema(response.json(), CONTRACT["components"]["schemas"]["Problem"])
    if code:
        assert response.json()["code"] == code


class FakeModels:
    def __init__(self):
        self.fail_embed = False
        self.fail_rerank = False
        self.delay = 0

    async def embed(self, texts, model=None, headers=None):
        import asyncio
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail_embed:
            raise RuntimeError("Embedding unavailable")
        return [[1.0, *([0.0]*1023)] for _ in texts]

    async def rerank(self, query, hits, top_n, headers=None):
        if self.fail_rerank:
            raise RuntimeError("Rerank unavailable")
        return [
            {**hit, "score_rerank": 0.9 if query.lower() in hit["text"].lower() else 0.1}
            for hit in hits[:top_n]
        ]


@pytest_asyncio.fixture
async def sessions():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to an index-owned PostgreSQL database")
    if make_url(url).database not in {"index", "index_test"}:
        pytest.fail("Tests may only use index or index_test")
    schema = "retrieval_test_" + uuid4().hex
    admin = create_async_engine(url)
    async with admin.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(
        url, pool_size=30, max_overflow=30,
        connect_args={"server_settings": {"search_path": schema+",public"}},
    )
    try:
        async with engine.begin() as connection:
            def migrate(sync_connection):
                from alembic import command
                from alembic.config import Config
                config = Config(str(ROOT / "services/retrieval/alembic.ini"))
                config.attributes["connection"] = sync_connection
                command.upgrade(config, "head")
                command.upgrade(config, "head")
            await connection.run_sync(migrate)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


@pytest_asyncio.fixture
async def api(sessions):
    models, cache = FakeModels(), FakeRedis()
    app = create_app(
        Settings(auth_dev_mode=True, events_enabled=False), sessions=sessions,
        models=models, redis=cache,
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://retrieval"
        ) as client:
            yield client, models, cache, sessions, app
    await cache.aclose()


def chunk(chunk_id, space="hr", document="doc-1", ordinal=0, **extra):
    return {
        "chunk_id": chunk_id, "document_id": document, "version_id": "v1",
        "space_id": space, "ordinal": ordinal, "heading_path": "Правила отпуска",
        "text": "Отпуск предоставляется по заявлению работника.", "anchor": "#"+chunk_id,
        "content_hash": "a"*64, "embedding": [1.0]+[0.0]*1023, **extra,
    }


async def namespace(api, generation="one", space="hr", chunks=None, active=True):
    client = api[0]
    response = await client.post("/v1/index/namespaces", headers=ADMIN, json={
        "space_id": space, "generation": generation,
    })
    assert_response(response, "/v1/index/namespaces", "post", 201)
    name = response.json()["namespace"]
    if chunks is not None:
        response = await client.post(
            f"/v1/index/namespaces/{name}/chunks:batchUpsert", headers=ADMIN,
            json={"embedding_model": "bge-m3", "chunks": chunks},
        )
        assert_response(response, "/v1/index/namespaces/{namespace}/chunks:batchUpsert", "post")
    if active:
        response = await client.post(f"/v1/index/namespaces/{name}:swap", headers=ADMIN,
                                     json={"alias": "space-"+space})
        assert_response(response, "/v1/index/namespaces/{namespace}:swap", "post")
    return name


async def search(api, headers=READER, **body):
    response = await api[0].post(
        "/v1/search", headers=headers,
        json={"query": "отпуск", "cache": False, **body},
    )
    assert_response(response, "/v1/search", "post")
    return response.json()
