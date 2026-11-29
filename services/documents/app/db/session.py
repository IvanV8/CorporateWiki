from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


def session_factory(url: str):
    engine = create_async_engine(url, pool_pre_ping=True)
    return engine, async_sessionmaker(engine, expire_on_commit=False)
