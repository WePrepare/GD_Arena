"""The AI panel in a human room: hearing, floor rules and a whole room on a fake."""

import array
import asyncio
import uuid

from services.briefs import service as briefs
from services.briefs.models import TopicBrief
from services.eventlog import service as eventlog
from services.panel_worker import hearing, lines
from services.panel_worker.floor import Conduct, Floor, fill_seats, inner_circle
from services.panel_worker.room import PanelRoom
from services.practice.personas import resolve_personas
from services.session import service as session_service
from services.speech import service as speech_service

LOUD = array.array("h", [4000, -4000] * 160).tobytes()  # 20 ms
QUIET = bytes(640)


def _feed(listener, frame, count, at):
    events = []
    for _ in range(count):
        at += 0.02
        if (event := listener.feed(frame, at)) is not None:
            events.append(event)
    return events, at


def test_a_turn_ends_on_quiet_but_waits_for_an_unfinished_sentence():
    listener = hearing.Listener()
    started, at = _feed(listener, LOUD, 20, 0.0)
    assert started == ["started"]
    done, at = _feed(listener, QUIET, 20, at)
    assert len(done) == 1 and done[0].end <= 0.42

    listener = hearing.Listener()
    _, at = _feed(listener, LOUD, 20, 0.0)
    listener.partial_text = "I disagree because"
    early, at = _feed(listener, QUIET, 20, at)
    assert early == []
    late, _ = _feed(listener, QUIET, 30, at)
    assert len(late) == 1


def _personas():
    cast = resolve_personas([{"preset": "arjun"}, {"preset": "bhavana"}])
    return {p["label"]: p for p in cast}


def test_a_silent_human_is_invited_before_an_ai_speaks_a_third_time():
    floor = Floor(personas=_personas(), humans={"A": "Asha"})
    floor.spoke("P1", 0, 3, "one")
    floor.spoke("P2", 3, 6, "two")
    label, cue, target = floor.grant(7)
    assert (cue, target) == ("invite", "A") and label == floor.moderator
    floor.spoke(label, 7, 9, "Asha?")
    assert floor.grant(10) == (None, None, "")  # the floor waits for the person


def test_no_ai_takes_the_floor_while_a_human_speaks():
    floor = Floor(personas=_personas(), humans={"A": "Asha"})
    floor.speaking_humans.add("A")
    assert floor.grant(5)[0] is None


def test_seats_are_the_same_for_the_same_seed_and_conduct_escalates():
    presets = [{"preset": k} for k in "abcdef"]
    assert fill_seats(presets, 2, 5, 7) == fill_seats(presets, 2, 5, 7)
    assert len(fill_seats(presets, 5, 5, 7)) == 0
    conduct = Conduct()
    assert [conduct.note("A", "you are an idiot") for _ in range(3)] == ["warn", "mute", "remove"]
    assert conduct.note("A", "I disagree with that") is None


def test_an_invented_figure_is_never_spoken():
    said = lines.guard("Offices cost 40% more. Teams learn faster together.", "", "")
    assert said == "Teams learn faster together."
    assert "40%" in lines.guard("Offices cost 40% more.", "Rent rose 40% in 2025.", "")


async def test_a_prepared_line_is_dropped_when_the_subject_changes():
    async def write(label):
        return "Mentoring suffers when juniors work remotely."

    async def speak(label, text):
        yield b"pcm"

    preparer = lines.Preparer(write, speak)
    preparer.prepare(["P1"], "remote work hurts mentoring of juniors")
    await asyncio.sleep(0.05)
    ready = await preparer.take("P1", "juniors lose mentoring in remote work")
    assert ready is not None and ready.audio == b"pcm"
    preparer.prepare(["P1"], "remote work hurts mentoring of juniors")
    await asyncio.sleep(0.05)
    assert await preparer.take("P1", "electricity bills and office rent budgets") is None


class FakeMedia:
    def __init__(self, delay: float = 0.0):
        self.played, self.told, self.removed, self.stops = [], [], [], 0
        self.delay = delay

    async def play(self, label, pcm):
        async for _ in pcm:
            pass
        await asyncio.sleep(self.delay)
        self.played.append(label)

    async def decode(self, mp3):
        async for chunk in mp3:
            yield chunk

    async def stop(self):
        self.stops += 1

    async def tell(self, message):
        self.told.append(message)

    async def remove(self, label):
        self.removed.append(label)


async def _hybrid_room(client, candidate_auth, session_factory) -> uuid.UUID:
    response = await client.post(
        "/api/v1/sessions",
        json={
            "topic": "Should companies make remote work the default?",
            "min_participants": 1,
            "max_participants": 6,
            "fill_with_ai": True,
            "video_required": False,
            "preparation_seconds": 0,
        },
        headers=candidate_auth,
    )
    assert response.status_code == 201, response.text
    sid = uuid.UUID(response.json()["id"])
    from services.auth import repository as auth_repo

    me = (await client.get("/api/v1/auth/me", headers=candidate_auth)).json()
    async with session_factory() as db:
        user = await auth_repo.get_user_by_email(db, me["email"])
        gd = await session_service.require_session(db, sid)
        await session_service.set_ready(db, gd, user, True)
        await session_service.start_session(db, gd)
        await db.commit()
    return sid


async def test_one_student_gets_a_panel_that_answers_and_yields(
    client, candidate_auth, session_factory
):
    sid = await _hybrid_room(client, candidate_auth, session_factory)
    media = FakeMedia()
    room = PanelRoom(sid, session_factory, media)
    assert await room.load()
    assert len(room.floor.personas) == 4  # five seats, one person

    for _ in range(20):
        await room.on_audio("A", LOUD)
    for _ in range(20):
        await room.on_audio("A", QUIET)
    await room.speaking_task
    assert media.played and media.played[-1] in room.floor.personas

    media.delay = 5
    room.speaking_task = asyncio.create_task(room.take_turn())
    await asyncio.sleep(0.2)
    for _ in range(10):
        await room.on_audio("A", LOUD)
    await asyncio.gather(room.speaking_task, return_exceptions=True)
    assert media.stops == 1  # the person won the floor

    async with session_factory() as db:
        spoken = {s.candidate_id for s in await speech_service.get_transcript(db, sid)}
        kinds = {e.kind for e in await eventlog.read(db, sid)}
    assert "A" in spoken and len(spoken) > 1
    assert {"line", "floor", "latency"} <= kinds

    # A replacement worker rebuilds the same table from the log.
    again = PanelRoom(sid, session_factory, FakeMedia())
    assert await again.load()
    assert set(again.floor.personas) == set(room.floor.personas)
    assert len(again.history) == len(room.history)
    await room.close()


def test_fishbowl_swaps_the_inner_circle_at_half_time():
    assert inner_circle(["B", "A", "C", "D"], 10, 600) == {"A", "B"}
    assert inner_circle(["B", "A", "C", "D"], 400, 600) == {"C", "D"}


async def test_a_brief_is_used_only_once_a_person_approves_it(
    client, candidate_auth, session_factory
):
    topic = "Should companies make remote work the default?"
    async with session_factory() as db:
        draft = TopicBrief(topic=topic, facts="- Rent is a large office cost.")
        db.add(draft)
        await db.commit()
        assert await briefs.approved_facts(db, topic) == ""
        draft.status = "approved"
        await db.commit()
        assert "Rent" in await briefs.approved_facts(db, topic)
    refused = await client.get("/api/v1/briefs", headers=candidate_auth)
    assert refused.status_code == 403


async def test_hands_typing_and_closing_in_a_live_room(client, candidate_auth, session_factory):
    sid = await _hybrid_room(client, candidate_auth, session_factory)
    now = [0.0]
    media = FakeMedia()
    room = PanelRoom(sid, session_factory, media, clock=lambda: now[0])
    assert await room.load()

    await room.on_data("A", {"type": "TYPED", "text": "Offices help new joiners learn."})
    await room.speaking_task
    assert {"CAPTION", "FLOOR"} <= {m["type"] for m in media.told}
    async with session_factory() as db:
        said = [s.text for s in await speech_service.get_transcript(db, sid)]
    assert "Offices help new joiners learn." in said

    await room.on_data("A", {"type": "HAND"})
    await room.speaking_task
    async with session_factory() as db:
        cues = [e.data.get("cue") for e in await eventlog.read(db, sid, kinds=(eventlog.Kind.FLOOR,))]
    assert cues[-1] == "hand"
    assert room.floor.grant(room.now())[0] is None  # the floor waits for them

    assert not room.closing_due()
    now[0] += room.duration - 40  # into the wrap-up
    assert room.closing_due()
    assert await room.take_turn() == room.floor.moderator
    assert room.closed and not room.closing_due()
    now[0] += 60
    assert await room.take_turn() is None  # nothing after the buzzer
    await room.close()
