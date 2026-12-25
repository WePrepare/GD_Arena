"""Solo practice: session setup, the conversation loop, and barge-in tracking.

Purpose:     Tests practice mode end to end at the room level: creating a solo
             session, a spoken turn being recorded and answered, a student
             talking over a persona (an interruption), the clock phases and
             guidance from `practice/timing.py`, and personas waiting for or
             staying silent around the student.
Why needed:  These are the behaviours that make a practice session feel like a
             real discussion and feed correct data (turns, interruptions) into
             scoring. The timing tests also cover the phase boundaries.
Contains:    the `_fast_room` fixture, the `PRACTICE` request body, helpers
             `_live_practice` (create + start a session) and `_room` (a room that
             captures sent frames), then tests for: seating and persona labels,
             unknown preset rejected, spoken turn answered, barge-in recorded as
             an interruption, phase boundaries, short-session pacing, conclusion
             guidance, silence after the student concludes, waiting for the
             student to finish, and one voice at a time.
Used by:     pytest (run with `pytest services/tests/test_practice.py`).
Depends on:  practice/engine.py, practice/personas.py and practice/timing.py
             (under test), session/repository.py, speech/stt.py and speech/tts.py
             (stub providers); fixtures from tests/conftest.py.
"""

import asyncio
import uuid

import pytest
from httpx import AsyncClient

from services.auth import repository as auth_repo
from services.practice import engine
from services.practice.engine import STUDENT_LABEL, PracticeRoom
from services.practice.personas import resolve_personas
from services.session import repository as session_repo
from services.session import service as session_service
from services.speech.stt import StubSTT, set_stt_provider
from services.speech.tts import StubTTS, set_tts_provider


@pytest.fixture(autouse=True)
def _fast_room(monkeypatch):
    """No real browser reports playback in tests, so do not wait for one."""
    monkeypatch.setattr(engine, "PLAYBACK_SLACK_SECONDS", 0.0)
    monkeypatch.setattr(engine, "LISTEN_HOLD_SECONDS", 0.05)


PRACTICE = {
    "topic": "Should remote work be the default?",
    "duration_seconds": 300,
    "preparation_seconds": 0,
    "personas": [{"preset": "arjun"}, {"preset": "bhavana"}],
}


async def _live_practice(client: AsyncClient, auth: dict) -> dict:
    """Create a practice session, ready up, start it and wait until it is LIVE."""
    # Create the practice session over the real API.
    created = await client.post("/api/v1/practice", json=PRACTICE, headers=auth)
    assert created.status_code == 201, created.text
    session = created.json()
    sid = session["id"]
    # Ready up, then start; with no preparation time it goes straight to LIVE.
    assert (
        await client.post(f"/api/v1/lobbies/{sid}/ready", json={"ready": True}, headers=auth)
    ).status_code == 200
    started = await client.post(f"/api/v1/sessions/{sid}/start", headers=auth)
    assert started.json()["state"] == "LIVE"
    return session


def _room(session_factory, session_id, name="Asha"):
    """Build a PracticeRoom wired to capture the frames it sends."""
    # Everything the room would send to the browser is appended here for assertions.
    sent: list[dict] = []

    async def send_json(frame: dict) -> None:
        """Capture JSON frames."""
        sent.append(frame)

    async def send_bytes(chunk: bytes) -> None:
        """Capture the size of binary chunks."""
        sent.append({"bytes": len(chunk)})

    return PracticeRoom(session_factory, uuid.UUID(session_id), name, send_json, send_bytes), sent


async def test_practice_session_seats_the_student_and_the_personas(
    client: AsyncClient, candidate_auth: dict
):
    """A practice session seats the student as 'A' and stores personas with their own labels."""
    # The student is seated as participant "A" in a "solo" session.
    created = await client.post("/api/v1/practice", json=PRACTICE, headers=candidate_auth)
    body = created.json()
    assert body["mode"] == "solo"
    assert [p["candidate_label"] for p in body["participants"]] == ["A"]
    # Personas are stored with labels that cannot collide with a candidate's.
    assert [p["label"] for p in resolve_personas(PRACTICE["personas"])] == ["P1", "P2"]


async def test_unknown_persona_preset_is_rejected(client: AsyncClient, candidate_auth: dict):
    """An unknown persona preset gives 422."""
    # Swap in a preset name that doesn't exist; validation must fail with 422.
    bad = {**PRACTICE, "personas": [{"preset": "nobody"}]}
    response = await client.post("/api/v1/practice", json=bad, headers=candidate_auth)
    assert response.status_code == 422


async def test_a_spoken_turn_is_recorded_and_a_persona_answers(
    client: AsyncClient, candidate_auth: dict, session_factory
):
    """A spoken turn is stored and a persona replies."""
    # Stub speech providers avoid any real STT/TTS; then start a live room.
    set_stt_provider(StubSTT())
    set_tts_provider(StubTTS())
    session = await _live_practice(client, candidate_auth)
    room, sent = _room(session_factory, session["id"])
    await room.load()

    # Simulate one spoken utterance, then wait for the personas' reply task to finish.
    await room.on_utterance_start()
    await asyncio.sleep(0.05)
    await room.on_utterance_end()
    await room.on_audio(b"some audio")
    assert room.burst is not None
    await asyncio.wait_for(room.burst, timeout=10)

    # The stored turns should start with the student, followed by at least one persona.
    async with session_factory() as db:
        turns = await session_repo.list_turns(db, room.session_id)
    speakers = [t.candidate_label for t in turns]
    assert speakers[0] == STUDENT_LABEL and any(s.startswith("P") for s in speakers[1:])
    assert any(f.get("type") == "PERSONA_AUDIO_START" for f in sent)
    await room.close()


async def test_cutting_a_persona_off_is_an_interruption(
    client: AsyncClient, candidate_auth: dict, session_factory
):
    """Talking over a persona is recorded as an interruption."""
    set_stt_provider(StubSTT())
    set_tts_provider(StubTTS())
    session = await _live_practice(client, candidate_auth)
    room, sent = _room(session_factory, session["id"])
    await room.load()

    # Let persona P1 start speaking in the background...
    persona_turn = asyncio.create_task(room._persona_turn("P1"))
    for _ in range(100):  # wait until the persona is mid-sentence
        if room.speaking:
            break
        await asyncio.sleep(0.05)
    assert room.speaking == "P1"

    # ...then the student barges in: playback must stop and P1's turn reports "cut off".
    await room.on_utterance_start()  # student talks over them
    assert await asyncio.wait_for(persona_turn, timeout=5) is True  # cut off
    assert any(f.get("type") == "STOP_AUDIO" for f in sent)
    await room.on_utterance_end()
    await room.on_audio(b"my interjection")

    # The student's stored turn must name P1 as the one they interrupted.
    async with session_factory() as db:
        turns = await session_repo.list_turns(db, room.session_id)
    student = next(t for t in turns if t.candidate_label == STUDENT_LABEL)
    assert student.interrupted_label == "P1"
    await room.close()


# --------------------------------------------------------------------------
# Clock awareness
# --------------------------------------------------------------------------


def test_phases_follow_the_clock():
    """Opening, middle, wrap-up, final and over follow the elapsed time."""
    from services.practice import timing as t

    # In a 300-second discussion, check one moment per phase.
    assert t.timing_for(10, 300).phase == t.OPENING
    assert t.timing_for(120, 300).phase == t.MIDDLE
    assert t.timing_for(250, 300).phase == t.WRAP_UP  # 50 s left
    assert t.timing_for(285, 300).phase == t.FINAL  # 15 s left
    assert t.timing_for(297, 300).phase == t.OVER
    # Long sessions start converging at 20% remaining, not just the last minute.
    assert t.timing_for(730, 900).phase == t.WRAP_UP


def test_short_sessions_keep_a_middle_and_the_middle_is_paced():
    """Short sessions keep a middle; the middle moves from building to testing the case."""
    from services.practice import timing as t

    # A 2-minute session is not half wrap-up: converging starts at 40% remaining.
    assert t.timing_for(60, 120).phase == t.MIDDLE
    assert t.timing_for(80, 120).phase == t.WRAP_UP
    # Early middle asks personas to build the case; late middle asks them to test it.
    early, late = t.timing_for(60, 300), t.timing_for(150, 300)
    assert "build the case" in t.guidance(early, concluded=False)
    assert "test the case" in t.guidance(late, concluded=False)
    assert t.timing_for(150, 300).lines_left == 10  # 150 s left / 14 s a line
    assert "about 10 more lines" in t.guidance(late, concluded=False)


def test_guidance_tells_personas_not_to_repeat_a_conclusion():
    """The clock guidance warns when someone has already concluded; conclusions are detected."""
    from services.practice import timing as t

    # In wrap-up, the guidance changes depending on whether someone already concluded.
    late = t.timing_for(250, 300)
    assert "ALREADY concluded" in t.guidance(late, concluded=True)
    assert "ALREADY" not in t.guidance(late, concluded=False)
    assert t.looks_like_conclusion("So, to sum up, we agree on flexibility.")
    assert not t.looks_like_conclusion("I think remote work is great.")


async def test_personas_stay_silent_once_the_student_has_concluded(
    client: AsyncClient, candidate_auth: dict, session_factory, monkeypatch
):
    """After the student concludes during wrap-up the personas say nothing more."""
    from services.practice import timing as t

    set_stt_provider(StubSTT())
    set_tts_provider(StubTTS())
    session = await _live_practice(client, candidate_auth)
    room, sent = _room(session_factory, session["id"])
    await room.load()

    # Pretend the discussion is in its closing minute and the student has wrapped up.
    async def closing():
        """Pretend the discussion is in its final stretch."""
        return t.timing_for(250, 300)

    # Force the room's clock to wrap-up and mark the discussion concluded, then trigger a reply.
    monkeypatch.setattr(room, "_timing", closing)
    room.concluded = True
    await room._burst()
    assert not any(f.get("type") == "PERSONA_AUDIO_START" for f in sent)
    await room.close()


async def test_personas_wait_for_the_student_to_finish(
    client: AsyncClient, candidate_auth: dict, session_factory
):
    """Personas hold their reply while the student is still talking."""
    set_stt_provider(StubSTT())
    set_tts_provider(StubTTS())
    session = await _live_practice(client, candidate_auth)
    room, sent = _room(session_factory, session["id"])
    await room.load()

    # While the student is "still talking", a reply attempt must say nothing.
    room.user_active = True  # the student is still mid-sentence
    room.last_speaker = STUDENT_LABEL
    task = asyncio.create_task(room._burst(hold=0.0))
    await asyncio.sleep(0.5)
    assert not any(f.get("type") == "PERSONA_AUDIO_START" for f in sent)

    # Once they stop, the same pending reply should go ahead.
    room.user_active = False  # they stop; now a persona may answer
    await asyncio.wait_for(task, timeout=10)
    assert any(f.get("type") == "PERSONA_AUDIO_START" for f in sent)
    await room.close()


async def test_a_new_burst_never_starts_over_a_live_line(
    client: AsyncClient, candidate_auth: dict, session_factory
):
    """A new reply is not started while a persona's line is in progress."""
    session = await _live_practice(client, candidate_auth)
    room, _ = _room(session_factory, session["id"])
    await room.load()
    # With a persona mid-line, asking for a new reply must be refused (one voice at a time).
    room.speaking = "P1"  # a persona is mid-line
    room._start_burst()
    assert room.burst is None  # refused: one voice at a time


def test_word_budget_shrinks_to_fit_the_time_left():
    from services.practice import timing as clock

    assert clock.word_budget(clock.timing_for(100, 600)) == 35  # plenty of time: phase cap
    assert clock.word_budget(clock.timing_for(588, 600)) == 20  # final: its own cap, fits too
    tight = clock.Timing(elapsed=590, remaining=10, duration=600, phase=clock.WRAP_UP)
    assert clock.word_budget(tight) == 15  # (10 s - 4 s margin) * 2.5 words/s
    assert clock.word_budget(clock.Timing(598, 2, 600, clock.FINAL)) == clock.MIN_WORDS_FITTED


def test_time_checks_are_owed_once_each():
    from services.practice import timing as clock

    done: set[str] = set()
    assert clock.time_check_due(clock.timing_for(100, 600), done) is None
    assert clock.time_check_due(clock.timing_for(300, 600), done) == "half"
    done.add("half")
    assert clock.time_check_due(clock.timing_for(320, 600), done) is None
    assert clock.time_check_due(clock.timing_for(500, 600), done) == "wrap"
    assert clock.time_check_due(clock.timing_for(585, 600), done) is None  # final: just close
    assert clock.remaining_phrase(clock.timing_for(420, 600)) == "about 3 minutes"
# --- fixes from the 2026-11-05 live test --------------------------------------------


async def test_addressed_matches_exact_and_close_spellings_but_not_other_words(
    client: AsyncClient, candidate_auth: dict, session_factory
):
    session = await _live_practice(client, candidate_auth)
    room, _ = _room(session_factory, session["id"])
    await room.load()  # P1 = Arjun, P2 = Bhavana
    assert room._addressed("Bhavana, what do you think?") == "P2"
    assert room._addressed("What about you, Bhavna?") == "P2"  # recogniser bent the name
    assert room._addressed("I had a banana for breakfast") is None
    assert room._addressed("Arjun, you first", exclude="P1") is None  # never address yourself
    assert "Bhavana" in room._stt_hint() and "Asha" in room._stt_hint()
    await room.close()


async def test_a_persona_asked_by_name_answers_next(
    client: AsyncClient, candidate_auth: dict, session_factory, monkeypatch
):
    set_tts_provider(StubTTS())
    session = await _live_practice(client, candidate_auth)
    room, _ = _room(session_factory, session["id"])
    await room.load()

    async def fake_generate(persona, when, cue=None, target="", repeated=""):
        if persona["name"] == "Arjun":
            return engine.Line(
                speak=True, text="Bhavana, what is your view on that?", is_conclusion=False
            )
        return engine.Line(speak=True, text="Here is my view.", is_conclusion=False)

    monkeypatch.setattr(room, "_generate", fake_generate)
    monkeypatch.setattr(engine.random, "random", lambda: 0.99)  # the random chain would stop
    room._start_burst(addressed="P1")
    await asyncio.wait_for(room.burst, timeout=10)
    assert [who for who, _ in room.lines] == ["Arjun", "Bhavana"]
    await room.close()


async def test_persona_prompt_has_the_ground_rules_and_the_students_earlier_points(
    client: AsyncClient, candidate_auth: dict, session_factory, monkeypatch
):
    from services.practice import timing as t

    session = await _live_practice(client, candidate_auth)
    room, _ = _room(session_factory, session["id"], name="Asha")
    await room.load()
    seen: dict = {}

    class Result:
        raw_text = "Fair enough."
        model = "fake"
        output_tokens = 3

    class FakeProvider:
        async def complete_text(self, *, system, prompt, max_tokens):
            seen["system"], seen["prompt"] = system, prompt
            return Result()

    monkeypatch.setattr(engine, "get_persona_llm_provider", lambda: FakeProvider())
    room.lines = [("Asha", "My commute dividend point: four hours saved a day.")]
    for i in range(20):  # push the early point out of the 16-line window
        room.lines.append(("Arjun" if i % 2 else "Bhavana", f"filler line {i}"))
    room.lines += [("Asha", "second point"), ("Asha", "third point"), ("Asha", "fourth point")]
    await room._generate(room.personas["P1"], t.timing_for(60, 300))
    assert "Never invent evidence" in seen["system"]
    assert "commute dividend" in seen["prompt"]  # kept although it left the window
    await room.close()


async def test_whisper_falls_back_to_cpu_when_cuda_is_unusable():
    from services.speech.stt import WhisperSTT

    class Seg:
        start, end, text, avg_logprob = 0.0, 1.0, " Hello Bhavana.", -0.2

    class Info:
        language = "en"

    class FakeModel:
        def __init__(self, broken: bool):
            self.broken, self.prompt = broken, None

        def transcribe(self, _audio, **kwargs):
            if self.broken:
                raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
            self.prompt = kwargs.get("initial_prompt")
            return [Seg()], Info()

    stt = WhisperSTT()
    models: list[FakeModel] = []

    async def fake_get_model():
        model = FakeModel(broken=stt._device != "cpu")
        models.append(model)
        return model

    stt._get_model = fake_get_model  # type: ignore[method-assign]
    result = await stt.transcribe(b"audio", hint="Group discussion. Bhavana.")
    assert result.utterances[0].text == "Hello Bhavana."
    assert stt._device == "cpu" and len(models) == 2
    assert models[1].prompt == "Group discussion. Bhavana."


# --- FR-14.17: replaying a missed moment ----------------------------------------


class _AudioTTS:
    name = "fake"
    mp3_bytes_per_second = 16_000
    produces_audio = True

    async def stream(self, text: str, voice_id: str):
        yield b"ID3"
        yield text.encode()


async def _seed_line(session_factory, session_id, label: str, start: float, text: str) -> None:
    from services.speech import repository as speech_repo
    from services.speech.models import TranscriptSegmentRow

    async with session_factory() as db:
        await speech_repo.add_segment(
            db,
            TranscriptSegmentRow(
                session_id=uuid.UUID(session_id),
                candidate_label=label,
                start=start,
                end=start + 5,
                text=text,
                confidence=0.9,
            ),
        )
        await db.commit()


async def test_a_panel_line_can_be_replayed_in_its_speakers_voice(
    client: AsyncClient, candidate_auth: dict, second_candidate: dict, session_factory
):
    created = await client.post("/api/v1/practice", json=PRACTICE, headers=candidate_auth)
    sid = created.json()["id"]
    await _seed_line(session_factory, sid, "P1", 4.0, "Asha, what is your take first?")
    await _seed_line(session_factory, sid, "A", 9.0, "I think so.")

    set_tts_provider(_AudioTTS())
    try:
        ok = await client.get(
            f"/api/v1/practice/{sid}/moment-audio", params={"seconds": 4.2}, headers=candidate_auth
        )
        assert ok.status_code == 200
        assert ok.headers["content-type"] == "audio/mpeg"
        assert b"Asha, what is your take first?" in ok.content

        # the student's own line is never synthesised
        own = await client.get(
            f"/api/v1/practice/{sid}/moment-audio", params={"seconds": 9.0}, headers=candidate_auth
        )
        assert own.status_code == 404
        # nothing was said then
        none = await client.get(
            f"/api/v1/practice/{sid}/moment-audio", params={"seconds": 50}, headers=candidate_auth
        )
        assert none.status_code == 404
        # someone else's session
        other = await client.get(
            f"/api/v1/practice/{sid}/moment-audio",
            params={"seconds": 4.0},
            headers=second_candidate,
        )
        assert other.status_code == 404
    finally:
        set_tts_provider(StubTTS())


async def test_with_no_voice_service_the_replay_returns_text_for_the_browser(
    client: AsyncClient, candidate_auth: dict, session_factory
):
    created = await client.post("/api/v1/practice", json=PRACTICE, headers=candidate_auth)
    sid = created.json()["id"]
    await _seed_line(session_factory, sid, "P2", 12.0, "Do you agree with Arjun?")
    set_tts_provider(StubTTS())
    response = await client.get(
        f"/api/v1/practice/{sid}/moment-audio", params={"seconds": 12}, headers=candidate_auth
    )
    assert response.status_code == 200
    assert response.json() == {
        "text": "Do you agree with Arjun?",
        "speaker": "Bhavana",
        "audio": False,
    }


async def test_a_practice_never_begun_does_not_lock_the_student_out(
    client: AsyncClient, candidate_auth: dict, session_factory
):
    """Going back from the room to change the topic used to end in "leave or finish it first"."""
    first = await client.post("/api/v1/practice", json=PRACTICE, headers=candidate_auth)
    second = await client.post("/api/v1/practice", json=PRACTICE, headers=candidate_auth)
    assert (first.status_code, second.status_code) == (201, 201), second.text

    # One live seat per student applies to practice too: one that has begun holds it.
    me = (await client.get("/api/v1/auth/me", headers=candidate_auth)).json()["email"]
    async with session_factory() as db:
        user = await auth_repo.get_user_by_email(db, me)
        gd = await session_service.require_session(db, uuid.UUID(second.json()["id"]))
        await session_service.set_ready(db, gd, user, True)
        await session_service.start_session(db, gd)
        await db.commit()
    third = await client.post("/api/v1/practice", json=PRACTICE, headers=candidate_auth)
    assert third.status_code == 409
