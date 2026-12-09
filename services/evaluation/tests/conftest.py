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
ANALYST = {"X-Dev-User": "alice:admin:hr", "X-Act-Token": "mock-act-token"}
DATASET_TIME = "2026-01-02T03:04:05Z"


class DatasetServer:
    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.examples = [
            {
                "id": f"example-{index}",
                "dataset_id": DATASET_ID,
                "question": f"Как подать заявку в отдел {index}?",
                "reference_answer": f"Заполните форму {index} и отправьте её в кадровую службу.",
                "bad_answer": f"Дождитесь звонка от отдела {index}.",
                "source_document": "Правила кадрового документооборота" if index % 2 == 0 else None,
                "status": "approved",
                "created_at": DATASET_TIME,
                "updated_at": DATASET_TIME,
            }
            for index in range(48)
        ]
        self.responses = {
            DATASET_ID: self.dataset(DATASET_ID, 7, len(self.examples)),
            "empty": self.dataset("empty", 1, 0),
            "forbidden": httpx.Response(403),
        }

    @staticmethod
    def dataset(dataset_id, version, approved):
        return httpx.Response(
            200,
            json={
                "id": dataset_id,
                "name": "Контрольные вопросы",
                "status": "ready",
                "version": version,
                "examples_total": approved,
                "examples_approved": approved,
                "created_at": DATASET_TIME,
                "updated_at": DATASET_TIME,
            },
        )

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path.removeprefix("/v1/datasets/")
        dataset_id, _, endpoint = path.partition("/")
        if endpoint == "examples" and dataset_id == DATASET_ID:
            start = int(request.url.params.get("cursor", "0"))
            end = start + int(request.url.params["limit"])
            body = {"items": self.examples[start:end]}
            if end < len(self.examples):
                body["next_cursor"] = str(end)
            return httpx.Response(200, json=body)
        return self.responses.get(dataset_id, httpx.Response(404))


@pytest_asyncio.fixture
async def sessions():
    url = os.environ.get("EVALUATION_TEST_DATABASE_URL") or os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set EVALUATION_TEST_DATABASE_URL to run PostgreSQL integration tests")
    if make_url(url).database not in {"evaluation", "evaluation_test"}:
        pytest.fail("Tests require an evaluation-owned PostgreSQL database (evaluation or evaluation_test)")

    schema = "evaluation_test_" + uuid4().hex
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
        eval_case_interval=0.025,
        sse_poll_interval=0.01,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(datasets.respond)) as outgoing:
        app = create_app(settings, sessions=sessions, dataset=DatasetClient(outgoing, "http://dataset"))
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://evaluation",
                headers=ANALYST,
            ) as client,
        ):
            yield client, datasets
