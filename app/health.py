import asyncio

from redis.asyncio import Redis
from sqlalchemy import text

from app.config import Settings
from app.database.session import connect


async def check():
    settings = Settings()
    engine, _ = connect(settings)
    redis = Redis.from_url(settings.redis_url.get_secret_value())
    try:
        async with asyncio.timeout(4), engine.connect() as connection:
            await connection.execute(text("SELECT 1 FROM notification_jobs LIMIT 1"))
            await redis.ping()
    finally:
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(check())
    except Exception as error:
        raise SystemExit(f"dependencies unavailable ({type(error).__name__})") from None
