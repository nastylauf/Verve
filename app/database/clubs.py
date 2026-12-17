from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models import Base


class ClubSlot(Base):
    __tablename__ = "club_slots"
    __table_args__ = (
        CheckConstraint("price > 0 AND (capacity IS NULL OR capacity > 0)"),
        Index("club_schedule", "language", "status", "starts_at"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    language: Mapped[str]
    topic: Mapped[str]
    description: Mapped[str]
    levels: Mapped[str]
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    timezone: Mapped[str]
    price: Mapped[int]
    capacity: Mapped[int | None]
    photo: Mapped[str]
    workbook: Mapped[str]
    workbook_kind: Mapped[str]
    # Retain historical data in metadata only, outside the ORM.
    words = mapped_column(String, nullable=True)
    __mapper_args__ = {"exclude_properties": ["words"]}
    meeting_url: Mapped[str]
    status: Mapped[str] = mapped_column(default="draft")


class Waitlist(Base):
    __tablename__ = "waitlist"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    language: Mapped[str] = mapped_column(primary_key=True)


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (Index("booking_capacity", "slot_id", "status", "reserved_until"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    slot_id: Mapped[int] = mapped_column(ForeignKey("club_slots.id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str]
    reserved_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[UUID] = mapped_column(ForeignKey("bookings.id"), primary_key=True)
    amount: Mapped[int]
    currency: Mapped[str] = mapped_column(default="RUB")
    provider_id: Mapped[str | None] = mapped_column(unique=True)
    payment_url: Mapped[str | None]


class Payment(Base):
    __tablename__ = "payments"
    provider_id: Mapped[str] = mapped_column(primary_key=True)
    order_id: Mapped[UUID] = mapped_column(ForeignKey("orders.id"), unique=True)
    status: Mapped[str]
    details: Mapped[dict] = mapped_column(JSONB)
