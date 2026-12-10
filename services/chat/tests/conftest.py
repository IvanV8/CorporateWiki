import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.main import create_app


class FakeRetrieval:
    def __init__(self):
        self.calls = []
        self.results = [
            {
                "chunk_id": "chunk-1",
                "document_id": "doc-1",
                "version_id": "version-1",
                "space_id": "hr",
                "heading_path": "Leave",
                "anchor": "#chunk-chunk-1",
                "text": "Annual leave is 28 days.",
                "score_rerank": 0.9,
                "rank": 1,
            }
        ]

    async def search(self, body, headers):
        self.calls.append((body.copy(), headers.copy()))
        return {"results": self.results, "timings": {"total_ms": 1}, "total_candidates": len(self.results)}


class FakeModels:
    def __init__(self):
        self.calls = []
        self.rewrites = []
        self.closed = False
        self.fail_rewrite = False

    async def rewrite(self, question, history, headers, user):
        self.rewrites.append(history)
        if self.fail_rewrite:
            raise RuntimeError("rewrite unavailable")
        return "Annual leave days"

    async def stream(self, messages, options, headers, user):
        self.calls.append(messages)
        try:
            for content in ["28 days [", "1] and [9", "9]."]:
                yield {"choices": [{"delta": {"content": content}, "finish_reason": None}]}
            yield {
                "choices": [{"delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 10},
            }
        finally:
            self.closed = True


class FakeDocuments:
    async def resolve(self, ids, headers):
        return {
            item: {
                "document_id": item,
                "accessible": True,
                "title": "Leave",
                "slug": "leave",
                "space_id": "hr",
            }
            for item in ids
        }


@pytest_asyncio.fixture
async def sessions():
    url = os.environ.get("CHAT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set CHAT_TEST_DATABASE_URL to run PostgreSQL integration tests")
    if make_url(url).database != "chat":
        pytest.fail("Tests may access only the chat database")
    schema = "chat_test_" + uuid4().hex
    admin = create_async_engine(url)
    async with admin.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    try:
        config = Config(str(Path(__file__).parents[1] / "alembic.ini"))

        def migrate(connection):
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            command.upgrade(config, "head")

        async with engine.begin() as conn:
            await conn.run_sync(migrate)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
        async with admin.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


@pytest_asyncio.fixture
async def api(sessions):
    app = create_app(
        Settings(auth_dev_mode=True, events_enabled=False),
        sessions=sessions,
        retrieval=FakeRetrieval(),
        models=FakeModels(),
        documents=FakeDocuments(),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"X-Dev-User": "alice:user:hr", "X-Act-Token": "forward-this"},
    ) as client:
        yield client, app
