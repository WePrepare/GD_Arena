import uuid
from enum import StrEnum

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from services.eventlog.models import SessionEventRow


class Kind(StrEnum):
    PHASE = "phase"
    TURN = "turn"
    LINE = "line"
    BID = "bid"
    FLOOR = "floor"
    NUDGE = "nudge"
    HAND = "raise_hand"
    CONDUCT = "conduct"
    SEAT = "seat"
    LATENCY = "latency"


async def append(
    session: AsyncSession,
    session_id: uuid.UUID,
    kind: Kind,
    *,
    at: float,
    actor: str = "",
    data: dict | None = None,
) -> SessionEventRow:
    row = SessionEventRow(
        session_id=session_id,
        kind=str(kind),
        at=round(max(0.0, at), 3),
        actor=actor,
        data=data or {},
    )
    session.add(row)
    await session.flush()
    return row


async def read(
    session: AsyncSession,
    session_id: uuid.UUID,
    *,
    until: float | None = None,
    kinds: tuple[Kind, ...] = (),
) -> list[SessionEventRow]:
    query = select(SessionEventRow).where(SessionEventRow.session_id == session_id)
    if until is not None:
        query = query.where(SessionEventRow.at <= until)
    if kinds:
        query = query.where(SessionEventRow.kind.in_([str(k) for k in kinds]))
    return list((await session.execute(query.order_by(SessionEventRow.id))).scalars())


async def erase(session: AsyncSession, session_id: uuid.UUID) -> None:
    await session.execute(
        delete(SessionEventRow).where(SessionEventRow.session_id == session_id)
    )


def export(rows: list[SessionEventRow]) -> list[dict]:
    return [{"at": r.at, "kind": r.kind, "actor": r.actor, **r.data} for r in rows]
