import asyncio
from datetime import UTC, datetime
from uuid import uuid4

from app.config import Settings
from app.database.models import NotificationJob
from app.database.session import connect


async def main():
    engine, sessions = connect(Settings())
    try:
        async with sessions.begin() as session:
            job = NotificationJob(
                type="smoke", scheduled_at=datetime.now(UTC), dedupe_key=f"smoke:{uuid4()}"
            )
            session.add(job)
            await session.flush()
        print(f"job id: {job.id}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as error:
        raise SystemExit(f"could not enqueue job ({type(error).__name__})") from None
