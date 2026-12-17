from datetime import date, datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models import Base


def owner(**kwargs):
    return mapped_column(ForeignKey("users.id", ondelete="CASCADE"), **kwargs)


class Preferences(Base):
    __tablename__ = "user_topics"
    user_id: Mapped[int] = owner(primary_key=True)
    language: Mapped[str] = mapped_column(primary_key=True)
    topics: Mapped[list] = mapped_column(JSONB)
    changed: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Digest(Base):
    __tablename__ = "digests"
    user_id: Mapped[int] = owner(primary_key=True)
    day: Mapped[date] = mapped_column(primary_key=True)
    pro: Mapped[bool]
    opened: Mapped[bool]
    sent: Mapped[bool]
    pause: Mapped[bool]


class Content(Base):
    __tablename__ = "daily_content"
    key: Mapped[str] = mapped_column(primary_key=True)
    body: Mapped[dict] = mapped_column(JSONB)


class Task(Base):
    __tablename__ = "user_tasks"
    __table_args__ = (
        UniqueConstraint("user_id", "day", "language", "pro", "kind", name="uq_task_kind"),
    )
    kind: Mapped[str] = mapped_column(server_default="article")
    audio_id: Mapped[str | None]
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = owner()
    day: Mapped[date]
    language: Mapped[str]
    pro: Mapped[bool]
    content: Mapped[str] = mapped_column(ForeignKey("daily_content.key"))
    feedback: Mapped[str | None]


class Binding(Base):
    __tablename__ = "task_messages"
    chat: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    message: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    task: Mapped[int] = mapped_column(ForeignKey("user_tasks.id", ondelete="CASCADE"))


class Pending(Base):
    __tablename__ = "pending_vocabulary"
    task: Mapped[int] = mapped_column(
        ForeignKey("user_tasks.id", ondelete="CASCADE"), primary_key=True
    )
    words: Mapped[list] = mapped_column(JSONB)


class Analytics(Base):
    __tablename__ = "user_analytics_logs"
    task: Mapped[int] = mapped_column(
        ForeignKey("user_tasks.id", ondelete="CASCADE"), primary_key=True
    )
    data: Mapped[dict] = mapped_column(JSONB)


class Completion(Base):
    __tablename__ = "daily_task_completed"
    task: Mapped[int] = mapped_column(
        ForeignKey("user_tasks.id", ondelete="CASCADE"), primary_key=True
    )
    completed: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Usage(Base):
    __tablename__ = "ai_usage"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    day: Mapped[date] = mapped_column(index=True)
    feature: Mapped[str]
    model: Mapped[str]
    reserved: Mapped[int] = mapped_column(BigInteger)
    cost: Mapped[int] = mapped_column(BigInteger)
    inputs: Mapped[int | None]
    outputs: Mapped[int | None]
    status: Mapped[str]
    characters: Mapped[int | None]


class Word(Base):
    __tablename__ = "user_vocabulary"
    __table_args__ = (
        UniqueConstraint("user_id", "language", "normalized", "sense", name="uq_word_sense"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = owner()
    language: Mapped[str]
    expression: Mapped[str]
    normalized: Mapped[str]
    sense: Mapped[str]
    translation: Mapped[str]
    example: Mapped[str]
    pinyin: Mapped[str]
    source: Mapped[str]
    next_review_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    known_count: Mapped[int] = mapped_column(server_default="0")


class AudioCache(Base):
    __tablename__ = "audio_cache"
    key: Mapped[str] = mapped_column(primary_key=True)
    file_id: Mapped[str]
    voice: Mapped[str]
    provider: Mapped[str]
