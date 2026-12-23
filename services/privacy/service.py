"""Consent, a student's own data (export, delete, dispute) and daily caps."""

import logging
import uuid

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from services.auth.models import User
from services.coaching.models import Drill
from services.common.config import settings
from services.common.errors import ConflictError, NotFoundError, PermissionDeniedError
from services.common.storage import get_object_store
from services.common.timeutil import utcnow
from services.evaluation.models import AgentOutput, CandidateScore, EvaluationJob, Report
from services.eventlog import service as eventlog
from services.eventlog.models import SessionEventRow
from services.privacy.models import Consent, ReviewRequest
from services.session.models import GDSession, Participant, SpeechEvent, Turn
from services.speech.models import AudioChunk, RollingStateRow, TranscriptSegmentRow

logger = logging.getLogger(__name__)

RECORDING = "recording"
SHARE_READINESS = "share_readiness"


async def grant(
    session: AsyncSession, user: User, kind: str, session_id: uuid.UUID | None = None
) -> Consent:
    row = Consent(
        user_id=user.id, kind=kind, version=settings.consent_version, session_id=session_id
    )
    session.add(row)
    await session.flush()
    return row


async def withdraw(session: AsyncSession, user: User, kind: str) -> None:
    await session.execute(
        update(Consent)
        .where(Consent.user_id == user.id, Consent.kind == kind, Consent.withdrawn_at.is_(None))
        .values(withdrawn_at=utcnow())
    )


async def consents(session: AsyncSession, user_id: uuid.UUID) -> list[Consent]:
    result = await session.execute(
        select(Consent).where(Consent.user_id == user_id, Consent.withdrawn_at.is_(None))
    )
    return list(result.scalars())


async def require_consent(session: AsyncSession, gd: GDSession, user: User) -> None:
    """Before the first session, and again before every assessed one (FR-2)."""
    if not settings.consent_required:
        return
    given = [
        c
        for c in await consents(session, user.id)
        if c.kind == RECORDING and c.version == settings.consent_version
    ]
    if not given or (gd.assessed and not any(c.session_id == gd.id for c in given)):
        raise PermissionDeniedError("consent is needed before this session")


async def check_daily_cap(session: AsyncSession, user: User) -> None:
    if not settings.daily_session_cap or user.role != "candidate":
        return
    if user.email == settings.synthetic_email:
        return
    midnight = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    count = await session.scalar(
        select(func.count())
        .select_from(Participant)
        .where(Participant.user_id == user.id, Participant.joined_at >= midnight)
    )
    if count >= settings.daily_session_cap:
        raise ConflictError("you have reached today's session limit; it resets at midnight UTC")


async def is_synthetic(session: AsyncSession, user_id: uuid.UUID) -> bool:
    if not settings.synthetic_email:
        return False
    email = await session.scalar(select(User.email).where(User.id == user_id))
    return email == settings.synthetic_email


async def export(session: AsyncSession, user: User) -> dict:
    """Everything held about this user (FR-30)."""

    async def rows(query):
        return list((await session.execute(query)).scalars())

    seats = await rows(select(Participant).where(Participant.user_id == user.id))
    sessions = []
    for seat in seats:
        gd = await session.get(GDSession, seat.session_id)
        lines = await rows(
            select(TranscriptSegmentRow)
            .where(
                TranscriptSegmentRow.session_id == seat.session_id,
                TranscriptSegmentRow.candidate_label == seat.candidate_label,
            )
            .order_by(TranscriptSegmentRow.start)
        )
        sessions.append(
            {
                "session_id": str(gd.id),
                "topic": gd.topic,
                "at": gd.created_at.isoformat(),
                "your_lines": [{"at": r.start, "text": r.text} for r in lines],
            }
        )
    reports = await rows(select(Report).where(Report.user_id == user.id))
    drills = await rows(select(Drill).where(Drill.user_id == user.id))
    return {
        "account": {"email": user.email, "name": user.full_name, "role": user.role},
        "sessions": sessions,
        "reports": [{"session_id": str(r.session_id), "body": r.body} for r in reports],
        "drills": [{"skill": d.skill, "status": d.status, "result": d.result} for d in drills],
        "consents": [
            {"kind": c.kind, "version": c.version, "at": c.created_at.isoformat()}
            for c in await consents(session, user.id)
        ],
    }


async def _delete_audio(session: AsyncSession, *where) -> None:
    store = get_object_store()
    result = await session.execute(select(AudioChunk).where(*where))
    for chunk in list(result.scalars()):
        await store.delete(chunk.storage_key)
        await session.delete(chunk)
    await session.flush()


async def delete_session_data(session: AsyncSession, session_id: uuid.UUID, user: User) -> str:
    """Delete a practice session entirely, or only your own words in a shared room."""
    gd = await session.get(GDSession, session_id)
    seat = None
    if gd is not None:
        seat = await session.scalar(
            select(Participant).where(
                Participant.session_id == session_id, Participant.user_id == user.id
            )
        )
    if gd is None or seat is None:
        raise NotFoundError("no such session of yours")
    if str(gd.state) in {"LIVE", "STARTING", "EVALUATING"}:
        raise ConflictError("wait for the session and its report to finish")
    if gd.mode == "solo":
        await _delete_audio(session, AudioChunk.session_id == session_id)
        jobs = select(EvaluationJob.id).where(EvaluationJob.session_id == session_id)
        for model in (AgentOutput, CandidateScore):
            await session.execute(delete(model).where(model.job_id.in_(jobs)))
        for model in (
            Report,
            EvaluationJob,
            TranscriptSegmentRow,
            RollingStateRow,
            SpeechEvent,
            Turn,
            SessionEventRow,
            ReviewRequest,
            Consent,
            Participant,
        ):
            await session.execute(delete(model).where(model.session_id == session_id))
        await session.delete(gd)
        await session.flush()
        return "session"
    label = seat.candidate_label
    await _delete_audio(
        session, AudioChunk.session_id == session_id, AudioChunk.candidate_label == label
    )
    await session.execute(
        delete(TranscriptSegmentRow).where(
            TranscriptSegmentRow.session_id == session_id,
            TranscriptSegmentRow.candidate_label == label,
        )
    )
    await session.execute(
        delete(Report).where(Report.session_id == session_id, Report.user_id == user.id)
    )
    await session.execute(
        update(CandidateScore)
        .where(CandidateScore.user_id == user.id)
        .where(
            CandidateScore.job_id.in_(
                select(EvaluationJob.id).where(EvaluationJob.session_id == session_id)
            )
        )
        .values(user_id=None)
    )
    # Other people's log stays; this speaker's words are taken out of it.
    await session.execute(
        delete(SessionEventRow).where(
            SessionEventRow.session_id == session_id,
            SessionEventRow.actor == label,
            SessionEventRow.kind == str(eventlog.Kind.LINE),
        )
    )
    return "your_data"


async def request_review(
    session: AsyncSession, session_id: uuid.UUID, user: User, reason: str
) -> ReviewRequest:
    """Rerun the evaluation for a disputed score; the first version is kept."""
    from services.evaluation import service as evaluation
    from services.session import repository as session_repo

    gd = await session_repo.get_session_by_id(session, session_id)
    if gd is None or await session_repo.get_participant(session, session_id, user.id) is None:
        raise NotFoundError("no such session of yours")
    if await session.scalar(
        select(ReviewRequest.id).where(
            ReviewRequest.session_id == session_id, ReviewRequest.user_id == user.id
        )
    ):
        raise ConflictError("you have already asked for this session to be looked at again")
    job = await evaluation.request_evaluation(session, gd, force_new_version=True)
    row = ReviewRequest(
        user_id=user.id,
        session_id=session_id,
        reason=reason,
        evaluation_version=job.evaluation_version,
    )
    session.add(row)
    await session.flush()
    return row
