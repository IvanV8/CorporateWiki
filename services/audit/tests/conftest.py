import os
import sys
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture
async def sessions():
    """Use a migrated, dedicated audit test database; never silently use a developer database."""
    url = os.environ.get("AUDIT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUDIT_TEST_DATABASE_URL to a migrated audit database")
    engine = create_async_engine(url)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
