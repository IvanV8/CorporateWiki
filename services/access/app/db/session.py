from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings


def database(settings: Settings):
    engine = create_async_engine(
        settings.database_url, pool_pre_ping=True, connect_args={"timeout": 5},
    )
    return engine, async_sessionmaker(engine, expire_on_commit=False)
