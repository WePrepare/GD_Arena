"""Book a slot; at its time open rooms of similar level, AI filling empty seats (FR-6)."""

import logging
import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from services.auth import repository as auth_repo
from services.auth.models import User
from services.coaching import service as coaching
from services.common.errors import ConflictError, NotFoundError
from services.common.timeutil import as_utc, utcnow
from services.notifications.models import NotificationKind
from services.notifications.service import notify
from services.privacy.models import Booking, Slot
from services.session import service as session_service
from services.session.schemas import SessionCreate

logger = logging.getLogger(__name__)

OPEN_AHEAD_SECONDS = 5 * 60


async def create_slot(
    session: AsyncSession, user: User, starts_at: datetime, seats: int, topic: str
) -> Slot:
    if as_utc(starts_at) <= utcnow():
        raise ConflictError("a slot must be in the future")
    slot = Slot(
        college_id=user.college_id,
        starts_at=starts_at,
        seats=seats,
        topic=topic,
        created_by=user.id,
    )
    session.add(slot)
    await session.flush()
    return slot


async def upcoming(session: AsyncSession, user: User) -> list[dict]:
    result = await session.execute(
        select(Slot)
        .where(Slot.session_id.is_(None), Slot.college_id.is_not_distinct_from(user.college_id))
        .order_by(Slot.starts_at)
        .limit(50)
    )
    slots = []
    for slot in result.scalars():
        count = await session.scalar(
            select(func.count()).select_from(Booking).where(Booking.slot_id == slot.id)
        )
        mine = await session.scalar(
            select(Booking.id).where(Booking.slot_id == slot.id, Booking.user_id == user.id)
        )
        slots.append(
            {
                "id": str(slot.id),
                "starts_at": as_utc(slot.starts_at).isoformat(),
                "seats": slot.seats,
                "booked": count,
                "mine": mine is not None,
            }
        )
    return slots


async def book(session: AsyncSession, slot_id: uuid.UUID, user: User) -> None:
    slot = await session.get(Slot, slot_id)
    if slot is None or slot.college_id != user.college_id or slot.session_id:
        raise NotFoundError("no such open slot")
    if await session.scalar(
        select(Booking.id).where(Booking.slot_id == slot_id, Booking.user_id == user.id)
    ):
        return
    session.add(Booking(slot_id=slot_id, user_id=user.id))
    await session.flush()


async def _level(session: AsyncSession, user_id: uuid.UUID) -> float:
    profile = coaching.profile(await coaching.skill_history(session, user_id))
    scores = [v["score"] for v in profile.values() if v["score"] is not None]
    return sum(scores) / len(scores) if scores else 5.0


async def open_due(session: AsyncSession) -> int:
    """Open the rooms for slots about to start. Called by the ticker."""
    result = await session.execute(select(Slot).where(Slot.session_id.is_(None)))
    opened = 0
    for slot in result.scalars():
        if (as_utc(slot.starts_at) - utcnow()).total_seconds() > OPEN_AHEAD_SECONDS:
            continue
        booked = await session.execute(select(Booking.user_id).where(Booking.slot_id == slot.id))
        users = list(booked.scalars())
        if not users:
            continue
        # Similar level sits together: sort, then cut into rooms.
        ranked = sorted([(await _level(session, u), str(u), u) for u in users])
        host = await auth_repo.get_user_by_id(session, slot.created_by)
        for start in range(0, len(ranked), slot.seats):
            group = [u for _, _, u in ranked[start : start + slot.seats]]
            gd = await session_service.create_session(
                session,
                host,
                SessionCreate(
                    topic=slot.topic,
                    min_participants=2,
                    max_participants=max(2, slot.seats),
                    video_required=False,
                    fill_with_ai=True,
                ),
            )
            for user_id in group:
                student = await auth_repo.get_user_by_id(session, user_id)
                try:
                    await session_service.join_by_code(session, student, gd.code)
                except ConflictError as exc:
                    logger.info("booked student not seated", extra={"error": str(exc)})
            await notify(
                session,
                group,
                NotificationKind.SESSION_STARTING,
                "Your booked discussion is open",
                f"Join with code {gd.code}.",
                session_id=gd.id,
                link=f"/lobby/{gd.id}",
            )
            slot.session_id = slot.session_id or gd.id
            opened += 1
    await session.flush()
    return opened
