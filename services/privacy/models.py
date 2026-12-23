import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from services.common.db import Base


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


def _user() -> Mapped[uuid.UUID]:
    return mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Consent(Base):
    __tablename__ = "consents"

    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = _user()
    kind: Mapped[str] = mapped_column(String(20), nullable=False)  # recording | share_readiness
    version: Mapped[str] = mapped_column(String(20), nullable=False)
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("gd_sessions.id", ondelete="CASCADE"), nullable=True
    )
    withdrawn_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = _now()


class ReviewRequest(Base):
    """A student disputing a score; it reruns with another judge and keeps both."""

    __tablename__ = "review_requests"

    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = _user()
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("gd_sessions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    evaluation_version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = _now()


class Slot(Base):
    """A bookable peer room; AI takes whatever seats are still empty at the start."""

    __tablename__ = "booking_slots"

    id: Mapped[uuid.UUID] = _id()
    college_id: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    seats: Mapped[int] = mapped_column(Integer, nullable=False)
    topic: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[uuid.UUID] = _user()
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("gd_sessions.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = _now()


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (UniqueConstraint("slot_id", "user_id", name="uq_booking_slot_user"),)

    id: Mapped[uuid.UUID] = _id()
    slot_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("booking_slots.id", ondelete="CASCADE"), index=True, nullable=False
    )
    user_id: Mapped[uuid.UUID] = _user()
    created_at: Mapped[datetime] = _now()
