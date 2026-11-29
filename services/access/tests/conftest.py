import os
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.main import create_app

SERVICE = Path(__file__).resolve().parents[1]


@pytest.fixture
def settings():
    private = Ed25519PrivateKey.generate()
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    private_pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()).decode()
    return Settings(env="dev", auth_dev_mode=True, scope_cache_backend="memory", relay_enabled=False,
                    act_keys={"test": public_pem}, act_private_keys={"test": private_pem},
                    act_signing_kid="test")


@pytest_asyncio.fixture
async def client(settings):
    app = create_app(settings)
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False),
                           base_url="http://test") as client:
        yield client
    await app.state.cache.close()
    await app.state.engine.dispose()


@pytest_asyncio.fixture
async def db_client(settings):
    url = os.environ.get("ACCESS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set ACCESS_TEST_DATABASE_URL to a disposable PostgreSQL database named access")
    settings = settings.model_copy(update={"database_url": url})
    if url.rsplit("/", 1)[-1].split("?", 1)[0] != "access":
        pytest.fail("Tests may only use a database named access")
    schema = "access_test_" + uuid4().hex
    admin_engine = create_async_engine(url)
    async with admin_engine.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    config = Config(str(SERVICE / "alembic.ini"))

    def upgrade(connection):
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        command.upgrade(config, "head")  # Required repeat-upgrade check, on a real empty schema.

    try:
        async with engine.begin() as connection:
            await connection.run_sync(upgrade)
        app = create_app(settings)
        app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False),
                               base_url="http://test") as client:
            yield client
        await app.state.cache.close()
        await app.state.engine.dispose()
    finally:
        await engine.dispose()
        async with admin_engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


async def seed(client, subject, roles=None, spaces=None):
    return await client.post("/internal/dev/users", json={
        "id": subject, "email": f"{subject}@example.test", "display_name": subject,
        "roles": roles or ["viewer"], "spaces": spaces or ["hr"],
    })


def dev(subject="alice", roles="viewer", spaces="hr"):
    return {"X-Dev-User": f"{subject}:{roles}:{spaces}"}
