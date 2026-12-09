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

from app.clients.evaluation import EvaluationClient
from app.config import Settings
from app.main import create_app

SERVICE = Path(__file__).resolve().parents[1]
ADMIN = {"X-Dev-User": "alice:admin:hr", "X-Act-Token": "dev-act-token"}
READER = {"X-Dev-User": "bob:reader:hr"}
EVALUATION_METRICS = {"accuracy": 0.9, "groundedness": 0.8, "citation_quality": 1}


class EvaluationServer:
    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.responses = {
            "finished": httpx.Response(
                200, json={"status": "succeeded", "metrics": {**EVALUATION_METRICS, "baseline_accuracy": 0.7}}
            ),
            "running": httpx.Response(200, json={"status": "running", "metrics": {}}),
            "failed": httpx.Response(200, json={"status": "failed", "metrics": {}}),
            "forbidden": httpx.Response(403),
            "outage": httpx.Response(503),
        }

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        evaluation_id = request.url.path.removeprefix("/v1/evaluations/")
        return self.responses.get(evaluation_id, httpx.Response(404))


@pytest_asyncio.fixture
async def sessions():
    url = os.environ.get("REGISTRY_TEST_DATABASE_URL") or os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set REGISTRY_TEST_DATABASE_URL to run PostgreSQL integration tests")
    if make_url(url).database not in {"registry", "registry_test"}:
        pytest.fail("Tests require a registry-owned PostgreSQL database (registry or registry_test)")

    schema = "registry_test_" + uuid4().hex
    admin = create_async_engine(url)
    try:
        async with admin.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
        try:
            config = Config(str(SERVICE / "alembic.ini"))

            def migrate(connection):
                config.attributes["connection"] = connection
                command.upgrade(config, "head")
                command.upgrade(config, "head")

            async with engine.begin() as connection:
                await connection.run_sync(migrate)
            yield async_sessionmaker(engine, expire_on_commit=False)
        finally:
            await engine.dispose()
            async with admin.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    finally:
        await admin.dispose()


@pytest_asyncio.fixture
async def api(sessions):
    evaluations = EvaluationServer()
    settings = Settings(auth_dev_mode=True, events_enabled=False)
    async with httpx.AsyncClient(transport=httpx.MockTransport(evaluations.respond)) as outgoing:
        evaluation = EvaluationClient(outgoing, "http://evaluation")
        app = create_app(settings, sessions=sessions, evaluation=evaluation)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://registry", headers=ADMIN
            ) as client,
        ):
            yield client, evaluations
