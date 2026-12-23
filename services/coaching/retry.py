"""Retry a moment: rebuild the room to just before a missed opening.

The new session has the same topic, panel and seed, and starts with the
transcript up to `LEAD_SECONDS` before the moment; the practice room restores its
memory from that, as it does on a reconnect. Both attempts can then be compared.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from services.auth.models import User
from services.common.errors import ConflictError, NotFoundError
from services.eventlog import service as eventlog
from services.session import repository as session_repo
from services.session import service as session_service
from services.session.models import GDSession
from services.session.schemas import SessionCreate
from services.speech import repository as speech_repo
from services.speech import service as speech_service

LEAD_SECONDS = 10.0
RETRY_SECONDS = 90


async def _own_solo(session: AsyncSession, session_id: uuid.UUID, user: User) -> GDSession:
    gd = await session_repo.get_session_by_id(session, session_id)
    if gd is None or gd.host_id != user.id:
        raise NotFoundError("no such practice session")
    if gd.mode != "solo" or gd.assessed:
        raise ConflictError("only a practice session can be retried")
    return gd


async def create(
    session: AsyncSession, session_id: uuid.UUID, user: User, seconds: float
) -> GDSession:
    original = await _own_solo(session, session_id, user)
    segments = await speech_service.get_transcript(session, original.id)
    start = max(0.0, seconds - LEAD_SECONDS)
    before = [s for s in segments if s.start < start]
    if not any(s.start >= start for s in segments):
        raise ConflictError("nothing was said at that moment")
    duration = int(min(max(start + RETRY_SECONDS, 60), 1800))
    gd = await session_service.create_session(
        session,
        user,
        SessionCreate(
            topic=original.topic,
            gd_type=original.gd_type,
            difficulty=original.difficulty,
            min_participants=1,
            max_participants=1,
            duration_seconds=duration,
            preparation_seconds=0,
            video_required=False,
            mode="solo",
            personas=original.personas,
        ),
    )
    gd.seed = original.seed
    gd.parent_session_id = original.id
    gd.retry_from_seconds = start
    for s in before:
        await speech_service.persist_segment(
            session, gd.id, s.candidate_id, s.start, s.end, s.text, s.confidence
        )
        await session_service.record_speech_tracked(session, gd, s.candidate_id, s.start, s.end)
    await session.flush()
    return gd


def _window(rows, start: float, names: dict[str, str]) -> list[dict]:
    return [
        {
            "at": round(r.start, 1),
            "speaker": names.get(r.candidate_label, r.candidate_label),
            "you": r.candidate_label == "A",
            "text": r.text,
        }
        for r in rows
        if start <= r.start <= start + RETRY_SECONDS
    ]


async def compare(session: AsyncSession, retry_id: uuid.UUID, user: User) -> dict:
    retried = await _own_solo(session, retry_id, user)
    if retried.parent_session_id is None:
        raise ConflictError("this session is not a retry")
    original = await _own_solo(session, retried.parent_session_id, user)
    start = retried.retry_from_seconds or 0.0
    names = {p["label"]: p["name"] for p in original.personas if "label" in p}
    names["A"] = "You"
    attempts = []
    for gd in (original, retried):
        lines = _window(await speech_repo.list_segments(session, gd.id), start, names)
        mine = [line for line in lines if line["you"]]
        attempts.append(
            {
                "session_id": str(gd.id),
                "lines": lines,
                "turns": len(mine),
                "first_spoke_after": round(mine[0]["at"] - start, 1) if mine else None,
            }
        )
    return {"from_seconds": start, "first": attempts[0], "retry": attempts[1]}


async def replay_log(session: AsyncSession, session_id: uuid.UUID, user: User) -> list[dict]:
    gd = await session_repo.get_session_by_id(session, session_id)
    if gd is None or gd.host_id != user.id or gd.mode != "solo":
        raise NotFoundError("no such practice session")
    return eventlog.export(await eventlog.read(session, session_id))
