from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings


def connect(settings: Settings):
    engine = create_async_engine(settings.database_url, pool_pre_ping=True, hide_parameters=True)
    return engine, async_sessionmaker(engine, expire_on_commit=False)
