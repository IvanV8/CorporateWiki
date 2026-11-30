import os
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import Base


@pytest_asyncio.fixture
async def database():
    url = os.environ.get('INGEST_TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set INGEST_TEST_DATABASE_URL to an ingest PostgreSQL database')
    if make_url(url).database not in {'ingest', 'ingest_test'}:
        pytest.fail('Integration tests may only connect to ingest or ingest_test database')
    schema = 'test_ingest_' + uuid4().hex
    owner = create_async_engine(url)
    async with owner.begin() as conn:
        await conn.execute(text('CREATE SCHEMA ' + schema))
    engine = create_async_engine(url, connect_args={'server_settings': {'search_path': schema}})
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield engine, async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
        async with owner.begin() as conn:
            await conn.execute(text('DROP SCHEMA ' + schema + ' CASCADE'))
        await owner.dispose()
