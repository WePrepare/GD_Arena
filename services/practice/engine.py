"""The solo-practice conversation loop.

One `PracticeRoom` per connected student. It owns the turn-taking between the
student and the AI personas:

* The browser detects the student's speech (VAD), tells us when an utterance
  starts and ends, and sends the audio. We transcribe it, store it as a normal
  speech event + transcript segment + tracked turn, and let the personas answer.
* A persona's turn is LLM text -> TTS audio streamed to the browser. If the
  student starts talking while a persona is still speaking, that is a barge-in:
  playback is cut, and the student's turn is recorded as an interruption of that
  persona - tracked, and penalised in the score, exactly as in a group session.

Everything it writes (speech events, transcript segments, turns) goes through the
same service functions the multiplayer path uses, so the observer, metrics and
the whole evaluation pipeline run on a practice session unmodified.

ponytail: one in-process loop per socket, personas never interrupt the student.
Add persona barge-in when a persona's `eagerness` should override waiting.
"""

import asyncio
import difflib
import logging
import random
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from services.llm import LLMError, get_persona_llm_provider
from services.practice import timing as clock
from services.realtime.hub import hub
from services.realtime.protocol import ServerEvent, server_frame
from services.realtime.ws import broadcast_turns
from services.session import repository as session_repo
from services.session import service as session_service
from services.session.models import GDSession
from services.session.state import SessionState
from services.speech import service as speech_service
from services.speech.stt import get_stt_provider
from services.speech.tts import (
    MP3_BYTES_PER_SECOND,
    TTSError,
    estimate_seconds,
    get_tts_provider,
)

logger = logging.getLogger(__name__)

STUDENT_LABEL = "A"
# A persona's audio is still audible for a moment after the student cuts in
# (the browser needs time to stop playback). Counting that tail is what makes a
# barge-in register as a genuine overlap - tune it to the client's stop latency.
BARGE_IN_TAIL_SECONDS = 0.6
# Silence after which a persona prompts the student.
IDLE_SECONDS = 14.0
# Near the end the table should not sit in silence waiting for a conclusion.
WRAP_UP_IDLE_SECONDS = 6.0
# After a persona speaks, chance that another persona follows on (max chain below).
CHAIN_PROBABILITY = 0.35
MAX_CHAIN = 2
OPENING_DELAY_SECONDS = 2.5
# After the student's words are transcribed, wait this long (and until nobody is
# mid-sentence or being transcribed) before a persona answers: hear them out first.
LISTEN_HOLD_SECONDS = 0.6
LISTEN_WAIT_LIMIT_SECONDS = 4.0
# Extra time allowed for the browser to finish playing a line before we give up
# waiting for its PLAYBACK_ENDED message.
PLAYBACK_SLACK_SECONDS = 4.0
# Utterances shorter than this are mic noise, not contributions.
MIN_WORDS = 2
# A persona line is ~45 words (~70 tokens); a tight cap keeps the reply quick.
PERSONA_MAX_TOKENS = 120
# Lines of the discussion each persona prompt carries: fewer input tokens, faster reply.
HISTORY_LINES = 10
# What a persona answers to stay quiet.
SILENT = "[SILENT]"
# Behaviour rules added to every persona prompt (found by the 2026-11-05 live test).
RULES = (
    "Ground rules:\n"
    "- Never invent evidence. Do not name a specific study, report, company or exact "
    "percentage as fact. Argue from reasoning and rough, hedged claims ('many studies "
    "suggest', 'in my experience'), or ask someone else for their evidence.\n"
    "- If the student asks you a question, answer that question first, using their own "
    "words and details (a number, a name, a term they coined).\n"
    "- If the student raises an unusual or unexpected angle, engage with it on its merits "
    "first: say what is interesting or doubtful about it. Only call something off-topic "
    "if it has nothing to do with the topic.\n"
    "- If you ask another panelist a question, ask them by name and wait for their answer; "
    "do not answer your own question.\n"
    "- Do not repeat a point, statistic or phrase already used in the discussion."
)

LINE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["speak", "is_conclusion", "text"],
    "properties": {
        # False = stay silent (e.g. the discussion was already concluded).
        "speak": {"type": "boolean"},
        # True = this line wraps the whole discussion up.
        "is_conclusion": {"type": "boolean"},
        "text": {"type": "string"},
    },
}


@dataclass(frozen=True, slots=True)
class Line:
    speak: bool
    text: str
    is_conclusion: bool


SendJson = Callable[[dict], Awaitable[None]]
SendBytes = Callable[[bytes], Awaitable[None]]


class PracticeRoom:
    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        session_id: uuid.UUID,
        student_name: str,
        send_json: SendJson,
        send_bytes: SendBytes,
    ) -> None:
        self.factory = factory
        self.session_id = session_id
        self.sid = str(session_id)
        self.student_name = student_name
        self._send_json = send_json
        self._send_bytes = send_bytes

        self.personas: dict[str, dict] = {}
        self.lines: list[tuple[str, str]] = []  # (speaker name, text)
        self.last_speaker: str | None = None
        self.last_activity = time.monotonic()

        self._started_at_gd: GDSession | None = None  # for the discussion clock
        self.speaking: str | None = None  # persona whose line is being generated/streamed
        self.playing: str | None = None  # persona whose audio is audible right now
        self.barge = asyncio.Event()
        self.cut_label: str | None = None  # persona the student last cut off
        self.user_started: float | None = None
        self.user_ended: float | None = None
        self.user_active = False
        self.burst: asyncio.Task | None = None
        self.idle: asyncio.Task | None = None
        self.warming: asyncio.Task | None = None  # connection warm-up for the persona model
        self.opened = False
        self.stt_pending = 0  # utterances still being transcribed
        self.playback_done = asyncio.Event()  # the browser finished playing the line
        # Someone (student or persona) has already wrapped the discussion up.
        self.concluded = False
        # A persona just put a question to another persona by name; that one answers next.
        self.pending_address: str | None = None

    # ------------------------------------------------------------------ setup

    async def load(self) -> GDSession:
        async with self.factory() as db:
            gd = await session_service.require_session(db, self.session_id)
            self.personas = {p["label"]: p for p in gd.personas}
            self._started_at_gd = gd
            warm = getattr(get_persona_llm_provider(), "warm_up", None)
            if warm is not None:
                self.warming = asyncio.create_task(warm())
            return gd

    async def start_session(self, user) -> None:
        """Student pressed start: ready up and begin preparation."""
        async with self.factory() as db:
            gd = await session_service.require_session(db, self.session_id)
            if SessionState(gd.state) in {SessionState.WAITING, SessionState.READY}:
                await session_service.set_ready(db, gd, user, True)
                await session_service.start_session(db, gd)
                await db.commit()
        await hub.broadcast(
            self.sid, server_frame(ServerEvent.SESSION_STARTED, self.sid, {"phase": "preparation"})
        )
        if self.idle is None:
            self.idle = asyncio.create_task(self._idle_loop(), name=f"practice-idle-{self.sid}")

    async def close(self) -> None:
        tasks = [t for t in (self.burst, self.idle) if t and not t.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ------------------------------------------------------------------ clock

    async def _timing(self) -> clock.Timing | None:
        """Where the discussion is on the clock, or None unless it is LIVE."""
        async with self.factory() as db:
            gd = await session_repo.get_session_by_id(db, self.session_id)
            if gd is None or SessionState(gd.state) is not SessionState.LIVE:
                return None
            self._started_at_gd = gd
            return clock.timing_for(
                session_service.elapsed_discussion_seconds(gd), float(gd.duration_seconds)
            )

    async def _live_clock(self) -> float | None:
        """Seconds into the discussion, or None unless the session is LIVE."""
        async with self.factory() as db:
            gd = await session_repo.get_session_by_id(db, self.session_id)
            if gd is None or SessionState(gd.state) is not SessionState.LIVE:
                return None
            self._started_at_gd = gd
            return session_service.elapsed_discussion_seconds(gd)

    def _now(self) -> float:
        gd = self._started_at_gd
        return session_service.elapsed_discussion_seconds(gd) if gd else 0.0

    # --------------------------------------------------------- student's turn

    async def on_utterance_start(self) -> None:
        if await self._live_clock() is None:
            return
        self.user_active = True
        self.last_activity = time.monotonic()
        self.user_started = self._now()
        if self.speaking:
            # Barge-in. It only counts as an interruption if the persona was audible.
            self.cut_label = self.playing
            self.barge.set()
            await self._send_json(server_frame(ServerEvent.STOP_AUDIO, self.sid, {}))
        elif self.burst and not self.burst.done():
            self.burst.cancel()
        await hub.broadcast(
            self.sid,
            server_frame(
                ServerEvent.SPEECH_STARTED,
                self.sid,
                {"candidate_label": STUDENT_LABEL, "start": self.user_started},
            ),
        )

    async def on_utterance_end(self) -> None:
        if self.user_started is not None:
            self.user_ended = max(self._now(), self.user_started)

    async def on_audio(self, blob: bytes) -> None:
        """The utterance's audio arrived: transcribe, record, let the personas answer."""
        start, end = self.user_started, self.user_ended
        cut, self.cut_label = self.cut_label, None
        self.user_started = self.user_ended = None
        self.user_active = False
        await hub.broadcast(
            self.sid,
            server_frame(
                ServerEvent.SPEECH_STOPPED,
                self.sid,
                {"candidate_label": STUDENT_LABEL, "start": start, "end": end},
            ),
        )
        if start is None or end is None or not blob:
            return

        self.stt_pending += 1
        try:
            transcription = await get_stt_provider().transcribe(blob, hint=self._stt_hint())
        except Exception as exc:  # STT vendor/runtime failure must not kill the room
            logger.warning("practice STT failed", extra={"error": str(exc)})
            await self._send_json(
                server_frame(
                    ServerEvent.ERROR, self.sid, {"code": "stt_failed", "message": str(exc)}
                )
            )
            return
        finally:
            self.stt_pending -= 1
        text = transcription.text.strip()
        if len(re.findall(r"\w+", text)) < MIN_WORDS:
            return

        when = await self._timing()
        if when and when.converging and clock.looks_like_conclusion(text):
            self.concluded = True
        changed, interrupts = await self._record(STUDENT_LABEL, start, end, text, interrupted=cut)
        self.lines.append((self.student_name, text))
        self.last_speaker = STUDENT_LABEL
        self.last_activity = time.monotonic()
        await self._announce(STUDENT_LABEL, self.student_name, text, changed, interrupts)
        await self._send_json(server_frame(ServerEvent.USER_TRANSCRIPT, self.sid, {"text": text}))
        self._start_burst(addressed=self._addressed(text), hold=LISTEN_HOLD_SECONDS)

    def on_playback_ended(self) -> None:
        """The browser finished playing (or gave up on) the persona's line."""
        self.playback_done.set()

    # ------------------------------------------------------------- recording

    async def _record(
        self, label: str, start: float, end: float, text: str, *, interrupted: str | None = None
    ):
        async with self.factory() as db:
            gd = await session_service.require_session(db, self.session_id)
            _, changed = await session_service.record_speech_tracked(
                db, gd, label, start, end, interrupted=interrupted
            )
            await speech_service.persist_segment(db, gd.id, label, start, end, text, 0.95)
            interrupts = await session_service.interruption_times(db, self.session_id)
            await db.commit()
        return changed, interrupts

    async def _announce(self, label, name, text, changed, interrupts) -> None:
        await hub.broadcast(
            self.sid,
            server_frame(
                ServerEvent.TRANSCRIPT_APPENDED,
                self.sid,
                {"candidate_label": label, "name": name, "text": text, "segments": 1},
            ),
        )
        await broadcast_turns(self.sid, changed, interrupts)

    # --------------------------------------------------------- persona's turn

    def _stt_hint(self) -> str:
        """Names the speech recogniser should spell right: the student's and the panel's."""
        names = [self.student_name, *(p["name"] for p in self.personas.values())]
        return "Group discussion. " + ", ".join(n for n in names if n) + "."

    def _addressed(self, text: str, exclude: str | None = None) -> str | None:
        """The persona a line is speaking to, by name (None if nobody is named).

        Exact whole-word match first; then a close spelling (>= 0.8 similarity, same
        first letter, 4+ letters), because speech recognition often bends names
        ("Bhavna", "Citra"). `exclude` stops a persona from addressing themselves.
        """
        lowered = text.lower()
        for label, persona in self.personas.items():
            if label == exclude:
                continue
            if re.search(rf"\b{re.escape(persona['name'].lower())}\b", lowered):
                return label
        for word in re.findall(r"[a-z]{4,}", lowered):
            for label, persona in self.personas.items():
                name = persona["name"].lower()
                if label == exclude or len(name) < 4 or word[0] != name[0]:
                    continue
                if difflib.SequenceMatcher(None, word, name).ratio() >= 0.8:
                    return label
        return None

    def _choose(self, addressed: str | None = None, converging: bool = False) -> str | None:
        if not self.personas:
            return None
        if addressed and addressed != self.last_speaker:
            return addressed
        pool = [p for label, p in self.personas.items() if label != self.last_speaker] or list(
            self.personas.values()
        )
        weights = [float(p.get("eagerness", 1.0)) for p in pool]
        if converging and not self.concluded:
            # Whoever naturally summarises is the one to close the discussion.
            weights = [
                w * 4 if "summaris" in p["persona"].lower() else w
                for w, p in zip(weights, pool, strict=False)
            ]
        return random.choices(pool, weights=weights)[0]["label"]

    def _start_burst(self, addressed: str | None = None, hold: float = 0.0) -> None:
        if self.speaking:
            return  # one voice at a time: never start a second line over a live one
        if self.burst and not self.burst.done():
            self.burst.cancel()
        self.burst = asyncio.create_task(self._burst(addressed, hold), name=f"practice-{self.sid}")

    async def _listen(self, hold: float) -> bool:
        """Wait until the student is done talking. False if they are still going."""
        await asyncio.sleep(hold)
        waited = 0.0
        while (self.user_active or self.stt_pending) and waited < LISTEN_WAIT_LIMIT_SECONDS:
            await asyncio.sleep(0.2)
            waited += 0.2
        return not self.user_active and not self.stt_pending

    async def _burst(self, addressed: str | None = None, hold: float = 0.0) -> None:
        """A persona answers; sometimes another follows on, then the floor is the student's."""
        early: asyncio.Task[Line] | None = None
        try:
            # The first reply is generated while the student is still being heard out:
            # the model call overlaps the listen pause instead of following it. If the
            # student carries on, the early line is dropped unused.
            when = await self._timing()
            if addressed is None and self.pending_address:
                # The student named nobody; the persona who was just asked answers.
                addressed = self.pending_address
            self.pending_address = None
            first = self._choose(addressed, bool(when and when.converging))
            if first and when and when.phase != clock.OVER and not self.user_active:
                early = asyncio.create_task(self._generate(self.personas[first], when))
            if not await self._listen(hold):
                return  # the student is still speaking; their next utterance re-triggers us
            for turn in range(MAX_CHAIN):
                when = await self._timing()
                if when is None or when.phase == clock.OVER:
                    return
                if self.concluded and when.converging:
                    return  # the discussion has been wrapped up: say nothing more
                if turn == 0 and first:
                    label, ready, early = first, early, None
                else:
                    # A persona who was asked a question by name answers it; otherwise
                    # the next speaker is picked as before.
                    label = self.pending_address or self._choose(None, when.converging)
                    ready = None
                    self.pending_address = None
                if label is None or self.user_active:
                    return
                cut = await self._persona_turn(label, ready)
                asked = self.pending_address is not None
                if cut or self.user_active or self.concluded:
                    return
                if not asked and random.random() > CHAIN_PROBABILITY:
                    return
                await asyncio.sleep(0.6)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("persona burst failed", extra={"session_id": self.sid})
        finally:
            if early and not early.done():
                early.cancel()

    async def _idle_loop(self) -> None:
        """Open the discussion, then nudge the student when the room goes quiet."""
        try:
            while True:
                await asyncio.sleep(1.0)
                if await self._live_clock() is None:
                    async with self.factory() as db:
                        gd = await session_repo.get_session_by_id(db, self.session_id)
                        if gd and SessionState(gd.state) in {
                            SessionState.ENDING,
                            SessionState.ENDED,
                            SessionState.EVALUATING,
                            SessionState.COMPLETED,
                            SessionState.FAILED,
                        }:
                            return
                    continue
                when = await self._timing()
                if when is None or when.phase == clock.OVER:
                    continue
                if when.converging and self.concluded:
                    continue
                quiet = time.monotonic() - self.last_activity
                nudge_after = WRAP_UP_IDLE_SECONDS if when.converging else IDLE_SECONDS
                busy = (
                    self.speaking
                    or self.user_active
                    or self.stt_pending
                    or (self.burst and not self.burst.done())
                )
                if busy:
                    continue
                if not self.opened and quiet >= OPENING_DELAY_SECONDS:
                    self.opened = True
                    self._start_burst()
                elif self.opened and quiet >= nudge_after:
                    self.last_activity = time.monotonic()
                    self._start_burst()
        except asyncio.CancelledError:
            raise

    async def _generate(self, persona: dict, when: clock.Timing) -> Line:
        others = ", ".join(
            p["name"] for p in self.personas.values() if p["label"] != persona["label"]
        )
        history = (
            "\n".join(f"{who}: {text}" for who, text in self.lines[-16:])
            or "(nobody has spoken yet)"
        )
        # The student's own earlier points, kept even after they scroll out of the
        # 16-line window, so "going back to my point from earlier" can be answered.
        said = [text for who, text in self.lines if who == self.student_name]
        earlier = said[:-3][-6:]
        if earlier:
            history = (
                f"Earlier points {self.student_name} made (still on the table):\n"
                + "\n".join(f"- {t[:240]}" for t in earlier)
                + "\n\n"
                + history
            )
        async with self.factory() as db:
            gd = await session_service.require_session(db, self.session_id)
            topic = gd.topic
        system = (
            f"You are {persona['name']}, taking part in a live spoken group discussion with "
            f"{self.student_name} (a student practising) and {others or 'nobody else'}.\n"
            f"Topic: {topic}\n\nYour persona:\n{persona['persona']}\n\n"
            "Speak the way people really talk. No lists, markdown, stage directions or name "
            f"prefix. Keep it to at most {clock.MAX_WORDS.get(when.phase, 45)} words. React to "
            "what was just said. If the student has not spoken yet, open with a clear point of "
            "view. Stay aware of the clock: you may mention time naturally (for example 'we are "
            "running short') but never contradict it.\n\n"
            + RULES
            + "\n\n"
            + clock.guidance(when, self.concluded)
            + f"\n\nReply with ONLY the words you say aloud. To stay silent, reply {SILENT}."
        )
        prompt = f"Discussion so far:\n{history}\n\nWhat do you say next?"
        provider = get_persona_llm_provider()
        began = time.monotonic()
        complete_text = getattr(provider, "complete_text", None)
        if complete_text is not None:
            result = await complete_text(
                system=system, prompt=prompt, max_tokens=PERSONA_MAX_TOKENS
            )
            text = result.raw_text.strip().strip('"')
            silent = not text or SILENT in text.upper()
            is_conclusion = not silent and clock.looks_like_conclusion(text)
        else:
            result = await provider.complete_json(
                system=system + '\n\nReturn JSON: {"speak": <bool>, "is_conclusion": <bool>, '
                '"text": "<what you say next>"}.',
                prompt=prompt,
                schema=LINE_SCHEMA,
                max_tokens=150,
            )
            text = str(result.data.get("text", "")).strip().strip('"')
            silent = not bool(result.data.get("speak", True)) or not text
            is_conclusion = bool(result.data.get("is_conclusion", False))
        logger.info(
            "persona line generated",
            extra={
                "session_id": self.sid,
                "model": result.model,
                "seconds": round(time.monotonic() - began, 2),
                "tokens": result.output_tokens,
            },
        )
        return Line(speak=not silent, text=text, is_conclusion=is_conclusion)

    async def _persona_turn(self, label: str, ready: "asyncio.Task[Line] | None" = None) -> bool:
        """One persona speaks. Returns True if the student cut them off.

        Two stages: the line is generated and streamed to the browser (`speaking`;
        nothing is audible yet), then the browser plays it (`playing`). Only
        audible speech is recorded and only cutting off audible speech counts as
        an interruption - talking over a persona who has not started yet does not.
        """
        persona = self.personas[label]
        when = await self._timing()
        if when is None or when.phase == clock.OVER:
            return False
        try:
            line = await (ready if ready else self._generate(persona, when))
        except LLMError as exc:
            logger.warning("persona turn failed", extra={"session_id": self.sid, "error": str(exc)})
            return False
        # A persona may choose silence (e.g. someone already concluded); a conclusion
        # given after someone else's is dropped rather than repeated.
        if not line.speak or (line.is_conclusion and self.concluded):
            return False
        text = line.text
        if self.user_active or await self._live_clock() is None:
            return False

        tts = get_tts_provider()
        self.speaking = label
        self.barge.clear()
        self.playback_done.clear()
        started_audio = False
        finished = False
        total_bytes = 0
        audio = tts.produces_audio
        try:
            await self._send_json(
                server_frame(
                    ServerEvent.PERSONA_AUDIO_START,
                    self.sid,
                    {
                        "candidate_label": label,
                        "name": persona["name"],
                        "text": text,
                        "audio": audio,
                        "gender": persona.get("gender", "f"),
                    },
                )
            )
            started_audio = True
            if audio:
                try:
                    async for chunk in tts.stream(text, persona["voice_id"]):
                        if self.barge.is_set():
                            return True  # cut before anything was audible
                        total_bytes += len(chunk)
                        await self._send_bytes(chunk)
                except TTSError as exc:
                    logger.warning("tts failed, falling back", extra={"error": str(exc)})
                    audio = False
                    await self._send_json(
                        server_frame(ServerEvent.PERSONA_AUDIO_FALLBACK, self.sid, {"text": text})
                    )
            if self.barge.is_set():
                return True
            duration = total_bytes / MP3_BYTES_PER_SECOND if audio else estimate_seconds(text)

            # The browser starts playing on READY; from here the persona holds the floor.
            start = await self._live_clock()
            if start is None:
                return False
            self.playing = label
            started_audio = True
            await self._send_json(
                server_frame(ServerEvent.PERSONA_AUDIO_READY, self.sid, {"candidate_label": label})
            )
            await hub.broadcast(
                self.sid,
                server_frame(
                    ServerEvent.SPEECH_STARTED,
                    self.sid,
                    {"candidate_label": label, "start": start},
                ),
            )
            # Hold the floor until the browser says the line is done (or the student
            # cuts in). The byte-count estimate is only the fallback.
            waits = [
                asyncio.create_task(self.barge.wait()),
                asyncio.create_task(self.playback_done.wait()),
            ]
            await asyncio.wait(
                waits,
                timeout=max(duration * 1.3, duration + PLAYBACK_SLACK_SECONDS),
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in waits:
                task.cancel()
            cut = self.barge.is_set()
            if cut:
                end = max(self._now(), start) + BARGE_IN_TAIL_SECONDS
            elif self.playback_done.is_set():
                end = max(self._now(), start)
            else:
                end = start + duration
            finished = True
            changed, interrupts = await self._record(label, start, end, text)
        finally:
            if started_audio and not finished:
                # Cancelled mid-line: make sure the browser does not keep talking.
                try:
                    await self._send_json(server_frame(ServerEvent.STOP_AUDIO, self.sid, {}))
                except Exception:  # noqa: BLE001 - the socket may already be gone
                    pass
            self.speaking = None
            self.playing = None

        if line.is_conclusion:
            self.concluded = True
        self.lines.append((persona["name"], text))
        self.pending_address = self._addressed(text, exclude=label)
        self.last_speaker = label
        self.last_activity = time.monotonic()
        await self._send_json(
            server_frame(
                ServerEvent.PERSONA_AUDIO_END, self.sid, {"candidate_label": label, "cut": cut}
            )
        )
        await hub.broadcast(
            self.sid,
            server_frame(
                ServerEvent.SPEECH_STOPPED,
                self.sid,
                {"candidate_label": label, "start": start, "end": end},
            ),
        )
        await self._announce(label, persona["name"], text, changed, interrupts)
        return cut
