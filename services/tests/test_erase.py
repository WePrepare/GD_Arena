"""A student deletes their data: `DELETE /v1/gd/candidate/{id}`, and one discussion at a time."""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, text

from services.ai_platform.bridge import platform_email
from services.auth import repository as auth_repo
from services.coaching.models import Drill
from services.common.config import settings
from services.common.db import Base
from services.evaluation import repository as eval_repo
from services.evaluation import service as evaluation
from services.evaluation.models import AgentOutput, CandidateScore, Report
from services.notifications.models import Notification
from services.observability.models import EvalCase, Span
from services.session import service as session_service
from services.session.models import GDSession, Participant
from services.speech import service as speech_service
from services.speech.models import TranscriptSegmentRow

ASHA, RAVI = "asha-0001", "ravi-0002"
SAID = "Remote work suits deep work better."
PRACTICE = {
    "topic": "Should companies make remote work the default?",
    "personas": [{"preset": "arjun"}, {"preset": "bhavana"}],
    "preparation_seconds": 0,
}
ROOM = {
    "topic": "Is hustle culture sustainable?",
    "min_participants": 2,
    "max_participants": 4,
    "preparation_seconds": 0,
}


@pytest.fixture(autouse=True)
def bridge_on(monkeypatch):
    monkeypatch.setattr(settings, "platform_bridge", True)


@pytest.fixture(autouse=True)
async def references_enforced(session_factory):
    """As Postgres does: deleting in the wrong order fails here too."""
    async with session_factory() as db:
        await db.execute(text("PRAGMA foreign_keys=ON"))
        assert await db.scalar(text("PRAGMA foreign_keys")) == 1


def _as(subject: str, role: str = "student") -> dict[str, str]:
    return {"X-Candidate-Id": subject, "X-Role": role}


async def _sign_in(client: AsyncClient, subject: str) -> dict[str, str]:
    pair = await client.post("/api/v1/auth/platform", headers=_as(subject))
    assert pair.status_code == 200, pair.text
    return {"Authorization": f"Bearer {pair.json()['access_token']}"}


async def _practise(client, factory, auth, subject: str) -> uuid.UUID:
    """A finished solo practice with a line, a drill, a trace of an AI call and a saved case."""
    made = await client.post("/api/v1/practice", json=PRACTICE, headers=auth)
    assert made.status_code == 201, made.text
    session_id = uuid.UUID(made.json()["id"])
    async with factory() as db:
        user = await auth_repo.get_user_by_email(db, platform_email(subject))
        gd = await session_service.require_session(db, session_id)
        await session_service.set_ready(db, gd, user, True)
        await session_service.start_session(db, gd)
        await speech_service.persist_segment(db, session_id, "A", 5, 9, SAID, 0.9)
        await db.commit()
    return session_id


async def _finish(factory, session_id: uuid.UUID) -> None:
    async with factory() as db:
        gd = await session_service.require_session(db, session_id)
        await session_service.end_session(db, gd)
        await evaluation.run_for_session(db, session_id)
        span = Span(kind="llm", session_id=str(session_id), prompt=SAID, started_at=gd.created_at)
        db.add(span)
        await db.flush()
        db.add(
            EvalCase(
                dataset="kept", source_span_id=span.id, system_prompt="", prompt=SAID,
                schema={}, expected={},
            )
        )
        await db.commit()


async def _count(factory, model, *where) -> int:
    async with factory() as db:
        return await db.scalar(select(func.count()).select_from(model).where(*where))


async def _everything_as_text(factory) -> str:
    """Every row of every table, to look for what should not be there."""
    async with factory() as db:
        rows = [
            str(row) for table in Base.metadata.sorted_tables
            for row in (await db.execute(select(table))).all()
        ]
    return "\n".join(rows)


async def test_deleting_a_students_data_leaves_nothing_of_theirs(client, session_factory):
    auth = await _sign_in(client, ASHA)
    session_id = await _practise(client, session_factory, auth, ASHA)
    await _finish(session_factory, session_id)
    await client.post("/api/v1/privacy/consent", json={"kind": "share_readiness"}, headers=auth)
    before = await _everything_as_text(session_factory)
    assert SAID in before and platform_email(ASHA) in before

    gone = await client.delete(f"/v1/gd/candidate/{ASHA}", headers=_as(ASHA))
    assert gone.status_code == 200, gone.text
    assert gone.json() == {"erased": ASHA, "removed": {"discussions": 1, "shared_rooms": 0}}
    async with session_factory() as db:
        for table in Base.metadata.sorted_tables:
            left = await db.scalar(select(func.count()).select_from(table))
            assert left == 0, f"{table.name} still has {left}"

    # Asking twice is not an error, and neither is a student who never came.
    for subject in (ASHA, "never-came"):
        again = await client.delete(f"/v1/gd/candidate/{subject}", headers=_as(subject))
        assert again.json() == {"erased": subject, "removed": {}}


async def test_only_the_student_or_an_admin_may(client, session_factory):
    await _sign_in(client, ASHA)
    url = f"/v1/gd/candidate/{ASHA}"
    for headers in ({}, _as(RAVI), _as("officer-1", "placement_officer")):
        assert (await client.delete(url, headers=headers)).status_code == 403
    assert (await client.delete(url, headers=_as("admin-1", "admin"))).status_code == 200


async def test_no_such_route_on_a_gd_of_its_own(client, monkeypatch):
    monkeypatch.setattr(settings, "platform_bridge", False)
    assert (await client.delete(f"/v1/gd/candidate/{ASHA}", headers=_as(ASHA))).status_code == 404


async def test_nothing_goes_while_a_discussion_is_under_way(client, session_factory):
    auth = await _sign_in(client, ASHA)
    done = await _practise(client, session_factory, auth, ASHA)
    await _finish(session_factory, done)
    live = await _practise(client, session_factory, auth, ASHA)
    url = f"/v1/gd/candidate/{ASHA}"
    assert (await client.delete(url, headers=_as(ASHA))).status_code == 409
    assert await _count(session_factory, GDSession) == 2
    await _finish(session_factory, live)
    assert (await client.delete(url, headers=_as(ASHA))).status_code == 200


async def _shared_room(client, factory) -> uuid.UUID:
    """Asha opens a room and Ravi joins; both speak and both are marked."""
    asha, ravi = await _sign_in(client, ASHA), await _sign_in(client, RAVI)
    made = await client.post("/api/v1/sessions", json=ROOM, headers=asha)
    assert made.status_code == 201, made.text
    session_id = uuid.UUID(made.json()["id"])
    joined = await client.post(
        "/api/v1/lobbies/join", json={"code": made.json()["code"]}, headers=ravi
    )
    assert joined.is_success, joined.text
    async with factory() as db:
        gd = await session_service.require_session(db, session_id)
        seats = (
            await db.execute(select(Participant).where(Participant.session_id == session_id))
        ).scalars()
        for seat in list(seats):
            user = await auth_repo.get_user_by_id(db, seat.user_id)
            await session_service.set_ready(db, gd, user, True)
        await db.commit()
    async with factory() as db:
        gd = await session_service.require_session(db, session_id)
        await session_service.start_session(db, gd)
        await speech_service.persist_segment(db, session_id, "A", 5, 9, SAID, 0.9)
        await speech_service.persist_segment(db, session_id, "B", 10, 14, "I disagree.", 0.9)
        await db.commit()
    await _finish(factory, session_id)
    return session_id


async def test_a_shared_room_keeps_the_others_and_passes_to_them(client, session_factory):
    session_id = await _shared_room(client, session_factory)
    gone = await client.delete(f"/v1/gd/candidate/{ASHA}", headers=_as(ASHA))
    assert gone.json()["removed"] == {"discussions": 0, "shared_rooms": 1}

    async with session_factory() as db:
        ravi = await auth_repo.get_user_by_email(db, platform_email(RAVI))
        gd = await db.get(GDSession, session_id)
        assert gd.host_id == ravi.id
        assert [p.user_id for p in gd.participants] == [ravi.id]
        lines = (await db.execute(select(TranscriptSegmentRow))).scalars()
        assert [line.text for line in lines] == ["I disagree."]
        assert await auth_repo.get_user_by_email(db, platform_email(ASHA)) is None
        assert await eval_repo.get_candidate_report(db, session_id, "B") is not None
    assert await _count(session_factory, AgentOutput, AgentOutput.candidate_label == "A") == 0
    assert await _count(session_factory, AgentOutput, AgentOutput.candidate_label == "B") > 0
    assert await _count(session_factory, Report, Report.candidate_label == "A") == 0
    assert await _count(session_factory, Span, Span.prompt.is_not(None)) == 0
    assert platform_email(ASHA) not in await _everything_as_text(session_factory)


async def test_one_discussion_goes_with_its_drill_lines_notices_and_ai_calls(
    client, session_factory
):
    auth = await _sign_in(client, ASHA)
    session_id = await _practise(client, session_factory, auth, ASHA)
    await _finish(session_factory, session_id)
    assert await _count(session_factory, Drill, Drill.source_session_id == session_id) == 1

    deleted = await client.delete(f"/api/v1/privacy/sessions/{session_id}", headers=auth)
    assert deleted.json() == {"deleted": "session"}
    assert SAID not in await _everything_as_text(session_factory)
    for model in (Span, EvalCase, Notification, CandidateScore):
        assert await _count(session_factory, model) == 0
    assert await _count(session_factory, Drill) == 1  # the exercise itself stays


async def test_a_discussion_whose_report_failed_can_still_be_deleted(client, session_factory):
    """It stays EVALUATING for good, and "wait for the report" was the only answer."""
    auth = await _sign_in(client, ASHA)
    session_id = await _practise(client, session_factory, auth, ASHA)
    async with session_factory() as db:
        gd = await session_service.require_session(db, session_id)
        await session_service.end_session(db, gd)
        job = await evaluation.request_evaluation(db, gd)
        await db.commit()
        url = f"/api/v1/privacy/sessions/{session_id}"
        assert (await client.delete(url, headers=auth)).status_code == 409  # being written
        await evaluation.fail_job(db, job, "no model answered")
        await db.commit()
    assert (await client.delete(url, headers=auth)).json() == {"deleted": "session"}
