"""Event log, coaching, retry, consent, your data, placement, booking and limits."""

import asyncio
import uuid
from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import update

from services.auth.models import User
from services.coaching.nudges import nudge
from services.common.config import settings
from services.common.timeutil import utcnow
from services.privacy import booking, retention
from services.session import service as session_service
from services.speech import service as speech_service

PRACTICE = {
    "topic": "Should companies make remote work the default?",
    "personas": [{"preset": "arjun"}, {"preset": "bhavana"}],
    "preparation_seconds": 0,
}


async def _practice(client, auth, **changes) -> dict:
    response = await client.post("/api/v1/practice", json={**PRACTICE, **changes}, headers=auth)
    assert response.status_code == 201, response.text
    return response.json()


async def _go(session_factory, session_id: str, email: str):
    from services.auth import repository as auth_repo

    async with session_factory() as db:
        user = await auth_repo.get_user_by_email(db, email)
        gd = await session_service.require_session(db, uuid.UUID(session_id))
        await session_service.set_ready(db, gd, user, True)
        await session_service.start_session(db, gd)
        await db.commit()


async def _say(session_factory, session_id: str, label: str, start: float, text: str):
    async with session_factory() as db:
        await speech_service.persist_segment(
            db, uuid.UUID(session_id), label, start, start + 4, text, 0.9
        )
        await db.commit()


async def _end(session_factory, session_id: str):
    async with session_factory() as db:
        gd = await session_service.require_session(db, uuid.UUID(session_id))
        await session_service.end_session(db, gd)
        await db.commit()


async def test_a_moment_can_be_retried_and_compared(
    client: AsyncClient, candidate_auth: dict, session_factory
):
    first = await _practice(client, candidate_auth)
    me = (await client.get("/api/v1/auth/me", headers=candidate_auth)).json()["email"]
    await _go(session_factory, first["id"], me)
    await _say(session_factory, first["id"], "P1", 5, "Remote work saves commuting time.")
    await _say(session_factory, first["id"], "P2", 40, "Asha, what do you think?")
    await _say(session_factory, first["id"], "P1", 46, "I will take that, then.")
    await _end(session_factory, first["id"])

    log = await client.get(f"/api/v1/coaching/sessions/{first['id']}/events", headers=candidate_auth)
    assert {"phase", "line"} <= {e["kind"] for e in log.json()}

    retried = await client.post(
        f"/api/v1/coaching/sessions/{first['id']}/retry",
        json={"seconds": 40},
        headers=candidate_auth,
    )
    assert retried.status_code == 201, retried.text
    new = retried.json()
    await _go(session_factory, new["id"], me)
    async with session_factory() as db:
        gd = await session_service.require_session(db, uuid.UUID(new["id"]))
        assert session_service.elapsed_discussion_seconds(gd) >= 30  # starts partway in
        assert len(await speech_service.get_transcript(db, gd.id)) == 1  # only what came before
    await _say(session_factory, new["id"], "A", 42, "I think juniors need mentoring.")
    both = (
        await client.get(f"/api/v1/coaching/sessions/{new['id']}/compare", headers=candidate_auth)
    ).json()
    assert both["first"]["turns"] == 0 and both["retry"]["turns"] == 1


async def test_the_plan_starts_with_a_baseline(client: AsyncClient, candidate_auth: dict):
    plan = (await client.get("/api/v1/coaching/profile", headers=candidate_auth)).json()["plan"]
    assert plan["focus"] is None and plan["minutes"] == 6
    started = await client.post("/api/v1/coaching/start", json={}, headers=candidate_auth)
    assert started.status_code == 201, started.text
    assert started.json()["duration_seconds"] == 360


def test_nudges_are_private_hints_and_never_in_assessed_mode():
    args = dict(line="Asha, your view?", student_name="Asha R", silent_for=0, since_last=99)
    assert "opening" in nudge(**args, assessed=False)
    assert nudge(**args, assessed=True) is None


async def test_consent_is_needed_when_required(
    client: AsyncClient, candidate_auth: dict, session_factory, monkeypatch
):
    monkeypatch.setattr(settings, "consent_required", True)
    gd = await _practice(client, candidate_auth)
    ready = f"/api/v1/lobbies/{gd['id']}/ready"
    refused = await client.post(ready, json={"ready": True}, headers=candidate_auth)
    assert refused.status_code == 403, refused.text
    given = await client.post(
        "/api/v1/privacy/consent", json={"kind": "recording"}, headers=candidate_auth
    )
    assert given.status_code == 204
    assert (await client.post(ready, json={"ready": True}, headers=candidate_auth)).is_success


async def test_a_student_can_export_and_delete_their_practice(
    client: AsyncClient, candidate_auth: dict, second_candidate: dict, session_factory
):
    gd = await _practice(client, candidate_auth)
    me = (await client.get("/api/v1/auth/me", headers=candidate_auth)).json()["email"]
    await _go(session_factory, gd["id"], me)
    await _say(session_factory, gd["id"], "A", 5, "My point about remote work.")
    await _end(session_factory, gd["id"])
    data = (await client.get("/api/v1/privacy/export", headers=candidate_auth)).json()
    assert data["sessions"][0]["your_lines"][0]["text"] == "My point about remote work."

    url = f"/api/v1/privacy/sessions/{gd['id']}"
    assert (await client.delete(url, headers=second_candidate)).status_code == 404
    assert (await client.delete(url, headers=candidate_auth)).json() == {"deleted": "session"}
    assert (await client.get("/api/v1/privacy/export", headers=candidate_auth)).json()[
        "sessions"
    ] == []


async def test_placement_sees_only_students_who_shared_from_its_own_college(
    client: AsyncClient, candidate_auth: dict, second_candidate: dict, host_auth, session_factory
):
    assert (await client.get("/api/v1/placement", headers=candidate_auth)).status_code == 403
    mine = (await client.get("/api/v1/auth/me", headers=candidate_auth)).json()
    other = (await client.get("/api/v1/auth/me", headers=second_candidate)).json()
    officer = (await client.get("/api/v1/auth/me", headers=host_auth)).json()
    async with session_factory() as db:
        for user, role, college in (
            (officer, "placement_officer", "c1"),
            (mine, "candidate", "c1"),
            (other, "candidate", "c2"),
        ):
            await db.execute(
                update(User)
                .where(User.email == user["email"])
                .values(role=role, college_id=college)
            )
        await db.commit()
    assert (await client.get("/api/v1/placement", headers=host_auth)).json()["students"] == []
    for auth in (candidate_auth, second_candidate):
        await client.post(
            "/api/v1/privacy/consent", json={"kind": "share_readiness"}, headers=auth
        )
    students = (await client.get("/api/v1/placement", headers=host_auth)).json()["students"]
    assert [s["name"] for s in students] == [mine["full_name"]]


async def test_a_booked_slot_opens_a_room_that_ai_will_fill(
    client: AsyncClient, candidate_auth: dict, host_auth: dict, session_factory
):
    slot = await client.post(
        "/api/v1/slots",
        json={
            "starts_at": (utcnow() + timedelta(minutes=3)).isoformat(),
            "seats": 4,
            "topic": "Is hustle culture sustainable?",
        },
        headers=host_auth,
    )
    assert slot.status_code == 201, slot.text
    booked = await client.post(f"/api/v1/slots/{slot.json()['id']}/book", headers=candidate_auth)
    assert booked.status_code == 204
    async with session_factory() as db:
        assert await booking.open_due(db) == 1
        await db.commit()
    mine = (await client.get("/api/v1/sessions", headers=candidate_auth)).json()
    assert "Is hustle culture sustainable?" in str(mine)


async def test_daily_cap_and_rate_limit(client: AsyncClient, candidate_auth: dict, monkeypatch):
    monkeypatch.setattr(settings, "daily_session_cap", 1)
    gd = await _practice(client, candidate_auth)
    left = await client.post(f"/api/v1/lobbies/{gd['id']}/leave", headers=candidate_auth)
    assert left.is_success, left.text
    again = await client.post("/api/v1/practice", json=PRACTICE, headers=candidate_auth)
    assert again.status_code == 409
    assert "today's session limit" in again.text

    monkeypatch.setattr(settings, "rate_limit_per_minute", 2)
    codes = [
        (await client.get("/api/v1/slots", headers=candidate_auth)).status_code for _ in range(4)
    ]
    assert 429 in codes


async def test_audio_past_retention_is_deleted(gd_session, session_factory):
    from services.common.storage import get_object_store
    from services.session.models import GDSession
    from services.speech.models import AudioChunk

    sid = uuid.UUID(gd_session["id"])
    async with session_factory() as db:
        await get_object_store().put("k", b"x")
        db.add(
            AudioChunk(
                session_id=sid, candidate_label="A", sequence=0, start=0, end=1, storage_key="k"
            )
        )
        await db.commit()
        assert await retention.purge_expired_audio(db) == 0
        await db.execute(
            update(GDSession)
            .where(GDSession.id == sid)
            .values(created_at=utcnow() - timedelta(days=100))
        )
        assert await retention.purge_expired_audio(db) == 1
        assert not await get_object_store().exists("k")


async def test_audio_retention_runs_by_itself_in_a_single_process_copy(
    session_factory, monkeypatch
):
    """The privacy page promises a date; nothing outside this process keeps it there."""
    runs = []

    async def purge(db):
        runs.append(db)
        if len(runs) == 1:
            raise RuntimeError("the disk is away")  # one bad day does not end the loop

    monkeypatch.setattr(retention, "purge_expired_audio", purge)
    loop = asyncio.create_task(retention.run_daily(session_factory, interval=0))
    while len(runs) < 3:
        await asyncio.sleep(0)
    loop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await loop
