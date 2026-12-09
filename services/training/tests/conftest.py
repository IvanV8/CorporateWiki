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

from app.clients.dataset import DatasetClient
from app.config import Settings
from app.main import create_app

SERVICE = Path(__file__).resolve().parents[1]
DATASET_ID = "approved"
TRAINER = {"X-Dev-User": "alice:admin:hr", "X-Act-Token": "forward-this"}
APPROVED_EXAMPLES = [
    {
        "question": f"Question {index}?",
        "reference_answer": f"Answer {index}.",
        "source_document": "Handbook",
        "source_version": "v1",
        "category": "Policy",
        "department": "HR",
    }
    for index in range(19)
]


class DatasetServer:
    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.responses = {
            DATASET_ID: httpx.Response(200, json={"version": 7, "examples_approved": 19}),
            f"{DATASET_ID}/examples": httpx.Response(
                200, json={"items": [{**example, "status": "approved"} for example in APPROVED_EXAMPLES]}
            ),
            "empty": httpx.Response(200, json={"version": 1, "examples_approved": 0}),
            "forbidden": httpx.Response(403),
        }

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        dataset_id = request.url.path.removeprefix("/v1/datasets/")
        return self.responses.get(dataset_id, httpx.Response(404))


@pytest_asyncio.fixture
async def sessions():
    url = os.environ.get("TRAINING_TEST_DATABASE_URL") or os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TRAINING_TEST_DATABASE_URL to run PostgreSQL integration tests")
    if make_url(url).database not in {"training", "training_test"}:
        pytest.fail("Tests require a training-owned PostgreSQL database (training or training_test)")

    schema = "training_test_" + uuid4().hex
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
    datasets = DatasetServer()
    settings = Settings(
        auth_dev_mode=True,
        events_enabled=False,
        training_step_interval=0.025,
        sse_poll_interval=0.01,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(datasets.respond)) as outgoing:
        app = create_app(settings, sessions=sessions, dataset=DatasetClient(outgoing, "http://dataset"))
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://training",
                headers=TRAINER,
            ) as client,
        ):
            yield client, datasets
