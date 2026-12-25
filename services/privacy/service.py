"""Consent, a student's own data (export, delete, dispute) and daily caps."""

import logging
import uuid

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from services.auth.models import PasswordResetToken, Profile, RefreshToken, User
from services.briefs.models import TopicBrief
from services.coaching.models import Drill
from services.common.config import settings
from services.common.errors import ConflictError, NotFoundError, PermissionDeniedError
from services.common.storage import get_object_store
from services.common.timeutil import utcnow
from services.evaluation.models import AgentOutput, CandidateScore, EvaluationJob, Report
from services.eventlog import service as eventlog
from services.eventlog.models import SessionEventRow
from services.notifications.models import Notification
from services.observability.models import EvalCase, EvalResult, Span
from services.privacy.models import Booking, Consent, ReviewRequest, Slot
from services.session.models import GDSession, Participant, SpeechEvent, Turn
from services.session.state import EvaluationState, SessionState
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


async def _delete_trace_text(session: AsyncSession, session_id: uuid.UUID) -> None:
    """The AI calls of a session, and saved copies of them: prompts hold what was said."""
    spans = select(Span.id).where(Span.session_id == str(session_id))
    cases = select(EvalCase.id).where(EvalCase.source_span_id.in_(spans))
    await session.execute(delete(EvalResult).where(EvalResult.case_id.in_(cases)))
    await session.execute(delete(EvalCase).where(EvalCase.source_span_id.in_(spans)))
    await session.execute(delete(Span).where(Span.session_id == str(session_id)))


async def _refuse_while_busy(session: AsyncSession, gd: GDSession) -> None:
    """A discussion under way, or a report being written, would write its rows back."""
    if gd.state in {SessionState.STARTING, SessionState.LIVE, SessionState.ENDING}:
        raise ConflictError("wait for the session and its report to finish")
    # A report that failed leaves its session EVALUATING for good, so ask the job.
    writing = await session.scalar(
        select(EvaluationJob.id)
        .where(
            EvaluationJob.session_id == gd.id,
            EvaluationJob.state.not_in(
                [str(EvaluationState.COMPLETED), str(EvaluationState.FAILED)]
            ),
        )
        .limit(1)
    )
    if writing is not None:
        raise ConflictError("wait for the session and its report to finish")


async def _delete_whole_session(session: AsyncSession, gd: GDSession) -> None:
    await _delete_audio(session, AudioChunk.session_id == gd.id)
    await _delete_trace_text(session, gd.id)
    jobs = select(EvaluationJob.id).where(EvaluationJob.session_id == gd.id)
    for model in (AgentOutput, CandidateScore):
        await session.execute(delete(model).where(model.job_id.in_(jobs)))
    # A drill stays on the student's list, without the lines quoted from this session.
    await session.execute(
        update(Drill)
        .where(Drill.source_session_id == gd.id)
        .values(source_session_id=None, moments=[])
    )
    await session.execute(update(Slot).where(Slot.session_id == gd.id).values(session_id=None))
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
        Notification,
        Participant,
    ):
        await session.execute(delete(model).where(model.session_id == gd.id))
    await session.execute(delete(GDSession).where(GDSession.id == gd.id))


async def _delete_own_words(session: AsyncSession, gd: GDSession, user: User, label: str) -> None:
    """One speaker's share of a room other people were in."""
    await _delete_audio(
        session, AudioChunk.session_id == gd.id, AudioChunk.candidate_label == label
    )
    # Every AI call in the room was sent everybody's lines.
    await _delete_trace_text(session, gd.id)
    await session.execute(
        delete(TranscriptSegmentRow).where(
            TranscriptSegmentRow.session_id == gd.id,
            TranscriptSegmentRow.candidate_label == label,
        )
    )
    await session.execute(
        delete(Report).where(Report.session_id == gd.id, Report.user_id == user.id)
    )
    jobs = select(EvaluationJob.id).where(EvaluationJob.session_id == gd.id)
    # The markers' notes on this speaker quote them.
    await session.execute(
        delete(AgentOutput).where(
            AgentOutput.job_id.in_(jobs), AgentOutput.candidate_label == label
        )
    )
    await session.execute(
        update(CandidateScore)
        .where(CandidateScore.user_id == user.id, CandidateScore.job_id.in_(jobs))
        .values(user_id=None)
    )
    await session.execute(
        update(Drill)
        .where(Drill.source_session_id == gd.id, Drill.user_id == user.id)
        .values(source_session_id=None, moments=[])
    )
    # Other people's log stays; this speaker's words are taken out of it.
    await session.execute(
        delete(SessionEventRow).where(
            SessionEventRow.session_id == gd.id,
            SessionEventRow.actor == label,
            SessionEventRow.kind == str(eventlog.Kind.LINE),
        )
    )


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
    await _refuse_while_busy(session, gd)
    if gd.mode == "solo":
        await _delete_whole_session(session, gd)
        return "session"
    await _delete_own_words(session, gd, user, seat.candidate_label)
    return "your_data"


async def erase_user(session: AsyncSession, user: User) -> dict[str, int]:
    """Everything held about this user, and the account itself.

    Their own practice goes whole. A room other people were in keeps those people's
    words and reports; this user's go, and a room they opened passes to somebody still
    in it. Nothing is deleted if one of their discussions is still under way.
    """
    seats = {
        seat.session_id: seat
        for seat in (
            await session.execute(select(Participant).where(Participant.user_id == user.id))
        ).scalars()
    }
    rooms = list(
        (
            await session.execute(
                select(GDSession)
                .where(or_(GDSession.host_id == user.id, GDSession.id.in_(list(seats))))
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )
    for gd in rooms:
        await _refuse_while_busy(session, gd)
    removed = {"discussions": 0, "shared_rooms": 0}
    for gd in rooms:
        others = [p.user_id for p in gd.participants if p.user_id != user.id]
        if gd.mode == "solo" or not others:
            await _delete_whole_session(session, gd)
            removed["discussions"] += 1
            continue
        seat = seats.get(gd.id)
        if seat is not None:
            await _delete_own_words(session, gd, user, seat.candidate_label)
        if gd.host_id == user.id:
            await session.execute(
                update(GDSession).where(GDSession.id == gd.id).values(host_id=others[0])
            )
        removed["shared_rooms"] += 1
    # Named one by one: SQLite does not follow ON DELETE unless it is told to.
    slots = select(Slot.id).where(Slot.created_by == user.id)
    await session.execute(delete(Booking).where(Booking.slot_id.in_(slots)))
    await session.execute(delete(Slot).where(Slot.created_by == user.id))
    await session.execute(
        update(CandidateScore).where(CandidateScore.user_id == user.id).values(user_id=None)
    )
    await session.execute(
        update(TopicBrief).where(TopicBrief.reviewed_by == user.id).values(reviewed_by=None)
    )
    for model in (
        Participant,
        Report,
        Drill,
        Consent,
        ReviewRequest,
        Booking,
        Notification,
        RefreshToken,
        PasswordResetToken,
        Profile,
    ):
        await session.execute(delete(model).where(model.user_id == user.id))
    await session.execute(delete(User).where(User.id == user.id))
    session.expunge_all()
    return removed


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
